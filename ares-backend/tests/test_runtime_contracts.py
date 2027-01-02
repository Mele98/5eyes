from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base
from main import app
from models.allocation import BuildingBlock, CapitalMarketAssumption, HouseMatrix, OptimizerPolicy, TargetAllocation
from models.clients import Client
from models.mandates import Mandate
from models.profiling import RiskAssessment
from models.review import AuditLog, AdvisoryLog, PriceHistory, Product, RecommendationHolding, RecommendationPosition, RecommendationRun, ReviewTrigger
from models.users import AdviserRegistration, User
from models.wealth import Cashflow, Goal, PlanningAssumption, WealthPosition
from routers.allocation import create_target_allocation, get_current_allocation_payload, update_cma
from price_updater import fetch_latest_price, refresh_all_prices, summarize_price_quality
from routers.auth import get_adviser_registration
from routers.clients import cashflow_summary
from routers.profiling import create_risk_assessment, get_current_risk_assessment, override_risk_assessment
import routers.review as review_router

from routers.review import (
    active_triggers,
    create_advisory_log_entry,
    create_document,
    create_trigger,
    dashboard_summary,
    generate_recommendation_run_endpoint,
    sign_document,
    upsert_position_holding,
)
from routers.review import auto_apply_product_id_mappings, auto_apply_product_reference_data
from routers.snapshots import create_snapshot, get_drift, list_snapshots
from routers.wealth import (
    _goal_horizon_from_date,
    create_cashflow,
    create_goal,
    create_wealth_position,
    delete_cashflow,
    delete_wealth_position,
    get_planning_assumptions_ui,
    list_wealth_positions,
    upsert_planning_assumptions,
    update_cashflow,
    update_wealth_position,
)
from services.auth import get_client_for_user_or_404, get_mandate_for_user_or_404
from services.eodhd_client import preview_eodhd_reference
from services.valuation_clock import bound_valuation_date
from services.foundation_example import FOUNDATION_CLIENT_NUMBER, FOUNDATION_MANDATE_NUMBER, upsert_foundation_example_case
from services.openfigi_client import preview_openfigi_mapping
from services.portfolio_engine import (
    _aligned_reference_price,
    _goal_weight,
    _growth_goals_for_equity_tilt,
    _inflate_real_goal_target_rappen,
    ALLOWED_HOUSE_MATRIX_PROFILES,
    ALLOWED_PRODUCT_ASSET_CLASSES,
    ALLOWED_PRODUCT_TYPES,
    build_recommendation_payload_from_run,
    build_target_payload_from_allocation,
    ensure_default_products,
    ensure_runtime_reference_data,
    generate_recommendation_run,
    generate_target_allocation,
)
from services.review_engine import (
    ReviewAnchorDataError,
    SYSTEM_TRIGGER_DRIFT,
    SYSTEM_TRIGGER_GOALS,
    SYSTEM_TRIGGER_MARKET_DATA,
    SYSTEM_TRIGGER_REVIEW,
    refresh_system_review_triggers,
)
import services.review_engine as review_engine_module
from schemas.profiling import RiskAssessmentCreate, RiskAssessmentOverride
from schemas.allocation import CapitalMarketAssumptionCreate, TargetAllocationCreate, TargetAllocationGenerateResponse
from schemas.review import (
    AdvisoryLogCreate,
    ContractDocumentCreate,
    ContractDocumentSign,
    RecommendationGenerateRequest,
    RecommendationHoldingUpsert,
    ReviewTriggerCreate,
)
from schemas.review import ProductIdMappingBatchApplyRequest, ProductReferenceBatchApplyRequest
from schemas.snapshots import StrategySnapshotCreate
from schemas.wealth import CashflowCreate, CashflowUpdate, GoalCreate, WealthPositionCreate, WealthPositionUpdate
from schemas.wealth import PlanningAssumptionCreate
from services.risk_scoring import profile_for_score_x10
# CCX-P4: Altbestands-Kanaltest -- prueft andere Gates; Publikation siehe
# tests/test_ccx_p4_allocation_publish.py (tests/ccx_p4_publication_support.py).
from tests.ccx_p4_publication_support import assume_published_allocation, assume_signable_decision  # noqa: E402,F401


@pytest.fixture()
def session_factory(tmp_path):
    db_path = tmp_path / "test_runtime_contracts.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    testing_session_local = sessionmaker(
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        bind=engine,
    )
    Base.metadata.create_all(bind=engine)
    try:
        yield testing_session_local
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def advisor_user():
    return User(
        id="advisor-1",
        username="advisor",
        password_hash="hash",
        full_name="Advisor User",
        role="advisor",
        is_active=1,
        created_at="2026-03-27T00:00:00.000Z",
        updated_at="2026-03-27T00:00:00.000Z",
    )


@pytest.fixture()
def other_advisor_user():
    return User(
        id="advisor-2",
        username="advisor2",
        password_hash="hash",
        full_name="Advisor Two",
        role="advisor",
        is_active=1,
        created_at="2026-03-27T00:00:00.000Z",
        updated_at="2026-03-27T00:00:00.000Z",
    )


def seed_client_and_mandate(session_factory, advisor_user) -> tuple[str, str]:
    with session_factory() as session:
        session.add(
            User(
                id=advisor_user.id,
                username=advisor_user.username,
                password_hash=advisor_user.password_hash,
                full_name=advisor_user.full_name,
                role=advisor_user.role,
                is_active=advisor_user.is_active,
                created_at=advisor_user.created_at,
                updated_at=advisor_user.updated_at,
            )
        )
        session.add(
            Client(
                id="client-1",
                client_number="C-100001",
                first_name="Max",
                last_name="Muster",
                country_of_residence="CH",
                language="DE",
                household_type="Einzelperson",
                client_classification="Privatkunde",
                is_professional_opt_out=0,
                is_qualified_investor=0,
                advisor_id=advisor_user.id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add(
            Mandate(
                id="mandate-1",
                client_id="client-1",
                mandate_number="M-100001",
                mandate_type="Anlageberatung",
                status="Aktiv",
                base_currency="CHF",
                advisory_language="DE",
                opened_at="2026-03-27",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
    return "client-1", "mandate-1"


def seed_foreign_client_and_mandate(session_factory, other_advisor_user) -> tuple[str, str]:
    with session_factory() as session:
        session.add(
            User(
                id=other_advisor_user.id,
                username=other_advisor_user.username,
                password_hash=other_advisor_user.password_hash,
                full_name=other_advisor_user.full_name,
                role=other_advisor_user.role,
                is_active=other_advisor_user.is_active,
                created_at=other_advisor_user.created_at,
                updated_at=other_advisor_user.updated_at,
            )
        )
        session.add(
            Client(
                id="client-foreign-1",
                client_number="C-200001",
                first_name="Fremd",
                last_name="Kunde",
                country_of_residence="CH",
                language="DE",
                household_type="Einzelperson",
                client_classification="Privatkunde",
                is_professional_opt_out=0,
                is_qualified_investor=0,
                advisor_id=other_advisor_user.id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add(
            Mandate(
                id="mandate-foreign-1",
                client_id="client-foreign-1",
                mandate_number="M-200001",
                mandate_type="Anlageberatung",
                status="Aktiv",
                base_currency="CHF",
                advisory_language="DE",
                opened_at="2026-03-27",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
    return "client-foreign-1", "mandate-foreign-1"


def complete_risk_questionnaire_answers(*, willingness_points: int = 4, **indices) -> list[dict]:
    """Antworten des Standard-Fragebogens (O-1/O-2: Punkte = Antworten).

    Default passt zu q_income 4 / q_obligations 4 / q_savings 12 / q_wealth 12 /
    "Mehr als 12 Jahre" und Bereitschaft je ``willingness_points``; andere
    Kombinationen ueber Options-Indizes (siehe standard_risk_payload).
    """
    from tests.risk_fixture_helpers import standard_risk_payload

    choice = dict(income=4, oblig=0, savings=4, wealth=4, horizon=5)
    choice.update(goal=willingness_points - 1, pref=willingness_points - 1, behav=willingness_points - 1)
    choice.update(indices)
    return standard_risk_payload(**choice)["answers"]


def test_runtime_routes_expose_frontend_contracts():
    # Bug-#6 (2026-06-07): app.routes enthaelt nun Mount-Eintraege
    # (StaticFiles /reporting/assets), die kein `methods`-Attribut haben.
    # Wir filtern auf die API-Routen.
    route_map = {
        (route.path, tuple(sorted(route.methods or [])))
        for route in app.routes
        if hasattr(route, "methods")
    }

    assert ("/mandates/{mandate_id}/risk-assessments", ("POST",)) in route_map
    assert ("/clients/{client_id}/cashflows/{cf_id}", ("DELETE",)) in route_map
    assert ("/mandates/{mandate_id}/triggers/system-refresh", ("POST",)) in route_map
    assert ("/building-blocks/current", ("GET",)) in route_map
    assert ("/admin/system/foundation-example", ("POST",)) in route_map
    assert ("/admin/system/audit-log", ("GET",)) in route_map
    assert ("/mandates/{mandate_id}/target-allocation/current/payload", ("GET",)) in route_map
    assert ("/mandates/{mandate_id}/recommendations/current/payload", ("GET",)) in route_map
    assert ("/mandates/{mandate_id}/recommendations/{run_id}/holdings", ("GET",)) in route_map
    assert ("/users/{user_id}/password", ("PUT",)) in route_map
    assert ("/clients/{client_id}/cashflow-projection", ("GET",)) in route_map
    assert ("/mandates/{mandate_id}/recommendations/{run_id}/positions/{position_id}/holding", ("PUT",)) in route_map
    assert ("/mandates/{mandate_id}/recommendations/{run_id}/positions/{position_id}/holding", ("DELETE",)) in route_map
    assert ("/products/openfigi/resolve", ("POST",)) in route_map
    assert ("/products/openfigi/apply", ("POST",)) in route_map
    assert ("/products/openfigi/auto-apply", ("POST",)) in route_map
    assert ("/products/{product_id}/market-override", ("PUT",)) in route_map
    assert ("/products/market-data/status", ("GET",)) in route_map
    assert ("/products/eodhd/resolve", ("POST",)) in route_map
    assert ("/products/eodhd/apply", ("POST",)) in route_map
    assert ("/products/eodhd/auto-apply", ("POST",)) in route_map
    assert ("/admin/system/compliance", ("GET",)) in route_map


def test_openfigi_mapping_preview_normalizes_isin_candidates(monkeypatch):
    import services.openfigi_client as openfigi_client

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return json.dumps(
                [
                    {
                        "data": [
                            {
                                "figi": "BBG000BLNNH6",
                                "ticker": "IBM",
                                "name": "INTL BUSINESS MACHINES CORP",
                                "exchCode": "US",
                                "compositeFIGI": "BBG000BLNNH6",
                                "shareClassFIGI": "BBG001S5S399",
                                "securityType": "Common Stock",
                                "securityType2": "Common Stock",
                                "marketSector": "Equity",
                                "securityDescription": "IBM",
                            }
                        ]
                    }
                ]
            ).encode("utf-8")

    def fake_urlopen(request, timeout=15):
        assert request.full_url == openfigi_client.OPENFIGI_MAPPING_URL
        payload = json.loads(request.data.decode("utf-8"))
        assert payload[0]["idType"] == "ID_ISIN"
        assert payload[0]["idValue"] == "CH0001341608"
        return FakeResponse()

    monkeypatch.setattr(openfigi_client, "urlopen", fake_urlopen)

    result = preview_openfigi_mapping(
        isin="CH0001341608",
        currency="CHF",
        context={"product_name": "UBS ETF Example"},
    )

    assert result["source"] == "openfigi"
    assert result["resolved_from"]["product_name"] == "UBS ETF Example"
    assert result["request_job"]["currency"] == "CHF"
    assert result["candidates"][0]["figi"] == "BBG000BLNNH6"
    assert result["candidates"][0]["ticker"] == "IBM"


def test_openfigi_mapping_preview_normalizes_space_separated_ticker(monkeypatch):
    """Kontrollrunde 2026-09-23: OpenFIGI liefert fuer nicht-US-Listings den
    Ticker im Bloomberg-Space-Format ("UBSG SW"). services.product_market_data
    erkennt nur '.', ':', '/', '=' als expliziten Market-Suffix -- ein rohes
    Leerzeichen fuehrt dazu, dass beim Preisabruf ein zweiter Suffix
    angehaengt wird ("UBSG SW" + Exchange "SW" -> "UBSG SW.SW", fuer keinen
    Provider aufloesbar). Seit OF-1 (Audit 2026-11/06 O5) wird der
    Boersenteil abgetrennt und ueber die explizite Tabelle auf den internen
    Boersencode abgebildet; der Kandidat traegt das blanke Symbol."""
    import services.openfigi_client as openfigi_client

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return json.dumps(
                [
                    {
                        "data": [
                            {
                                "figi": "BBG00ABCDEFG",
                                "ticker": "UBSG SW",
                                "name": "UBS GROUP AG",
                                "exchCode": "SW",
                                "compositeFIGI": "BBG00COMP",
                                "securityType": "Common Stock",
                            }
                        ]
                    }
                ]
            ).encode("utf-8")

    def fake_urlopen(request, timeout=15):
        return FakeResponse()

    monkeypatch.setattr(openfigi_client, "urlopen", fake_urlopen)

    result = preview_openfigi_mapping(isin="CH0244767585", currency="CHF")

    # OF-1 / Audit O5: blankes Symbol plus interner Boersencode statt eines
    # aus dem Bloomberg-Code gebauten Suffixes ("VWRL LN" -> "VWRL.LN" loeste
    # kein Provider auf). Die Yahoo-Notation entsteht erst im Lookup.
    candidate = result["candidates"][0]
    assert candidate["ticker"] == "UBSG"
    assert candidate["exchange_code"] == "SW"
    assert candidate["exchange_code_status"] == "mapped"
    from services.product_market_data import provider_lookup_symbol

    assert provider_lookup_symbol(candidate["ticker"], candidate["exchange_code"], "yfinance") == "UBSG.SW"


def test_openfigi_mapping_preview_requires_basis():
    with pytest.raises(ValueError):
        preview_openfigi_mapping()


def test_product_model_supports_mapping_fields(session_factory):
    with session_factory() as session:
        product = Product(
            id="prod-map-1",
            isin="CH0001341608",
            symbol=None,
            figi="BBG000BLNNH6",
            composite_figi="BBG000BLNNH6",
            share_class_figi="BBG001S5S399",
            exchange_code="SW",
            market_sector="Equity",
            security_type="Common Stock",
            security_type2="Common Stock",
            mapping_provider="openfigi",
            mapping_resolved_at="2026-03-28T10:00:00.000Z",
            reference_data_provider="eodhd",
            reference_data_refreshed_at="2026-03-28T10:05:00.000Z",
            product_name="Mapped Product",
            provider="Test Provider",
            product_type="ETF",
            asset_class="Aktien",
            currency="CHF",
            is_active=1,
            created_at="2026-03-28T00:00:00.000Z",
            updated_at="2026-03-28T00:00:00.000Z",
        )
        session.add(product)
        session.commit()
        stored = session.query(Product).filter(Product.id == "prod-map-1").one()

    assert stored.figi == "BBG000BLNNH6"
    assert stored.exchange_code == "SW"
    assert stored.mapping_provider == "openfigi"
    assert stored.reference_data_provider == "eodhd"


def test_eodhd_reference_preview_scores_exact_isin_and_currency_matches(monkeypatch):
    import services.eodhd_client as eodhd_client

    monkeypatch.setattr(
        eodhd_client,
        "_search_eodhd",
        lambda query, limit=10: [
            {
                "Code": "UBSG",
                "Exchange": "SW",
                "Name": "Auto Map Product",
                "Type": "ETF",
                "Currency": "CHF",
                "ISIN": "CH0001341608",
            },
            {
                "Code": "UBSG",
                "Exchange": "US",
                "Name": "Auto Map Product ADR",
                "Type": "ADR",
                "Currency": "USD",
                "ISIN": "US0001341608",
            },
        ],
    )

    result = preview_eodhd_reference(
        isin="CH0001341608",
        symbol="UBSG",
        product_name="Auto Map Product",
        exchange_code="SW",
        currency="CHF",
        context={"product_name": "Auto Map Product"},
    )

    assert result["source"] == "eodhd"
    assert result["query_used"]["type"] == "isin"
    assert result["candidates"][0]["exchange_code"] == "SW"
    assert result["candidates"][0]["currency"] == "CHF"
    assert result["candidates"][0]["match_score"] > result["candidates"][1]["match_score"]


def test_eodhd_preview_rate_limit_error_maps_to_http_429(monkeypatch):
    """Mega-Audit (2026-08-04): eodhd_client wirft jetzt typisiert
    RateLimitError statt generischem RuntimeError bei HTTP 429 -- der
    Router muss das explizit auf 429 statt eines unbehandelten 500 mappen
    (RateLimitError erbt NICHT von RuntimeError)."""
    from routers.review import _preview_eodhd_or_raise
    from services.market_data.exceptions import RateLimitError

    def _boom(**_kwargs):
        raise RateLimitError("EODHD 429 Too Many Requests")

    monkeypatch.setattr("routers.review.preview_eodhd_reference", _boom)

    with pytest.raises(HTTPException) as exc_info:
        _preview_eodhd_or_raise(
            product=None, isin="CH0001341608", symbol=None,
            product_name=None, exchange_code=None, currency=None,
        )
    assert exc_info.value.status_code == 429


def test_price_quality_exposes_isin_only_direct_lookup(session_factory):
    with session_factory() as session:
        session.add(
            Product(
                id="prod-isin-only",
                isin="CH0001341608",
                symbol=None,
                product_name="ISIN Only Product",
                provider="Test Provider",
                product_type="ETF",
                asset_class="Aktien",
                currency="CHF",
                is_active=1,
                created_at="2026-03-28T00:00:00.000Z",
                updated_at="2026-03-28T00:00:00.000Z",
            )
        )
        session.commit()
        quality = summarize_price_quality(session)

    assert quality["direct_lookup_products_count"] == 1
    assert quality["direct_isin_lookup_products_count"] == 1
    assert quality["direct_symbol_lookup_products_count"] == 0


def test_fetch_latest_prices_batch_flags_isin_only_products(session_factory):
    with session_factory() as session:
        product = Product(
            id="prod-isin-batch",
            isin="CH0001341608",
            symbol=None,
            product_name="ISIN Batch Product",
            provider="Test Provider",
            product_type="ETF",
            asset_class="Aktien",
            currency="CHF",
            is_active=1,
            created_at="2026-03-28T00:00:00.000Z",
            updated_at="2026-03-28T00:00:00.000Z",
        )
        points, failures = refresh_all_prices.__globals__["fetch_latest_prices_batch"]([product])

    assert not points
    assert failures[product.id]["lookup_mode"] == "direct_isin"
    assert "nur ISIN" in failures[product.id]["error"]


def test_auto_apply_openfigi_mapping_enriches_isin_only_products(session_factory, advisor_user, monkeypatch):
    import routers.review as review_router_module

    with session_factory() as session:
        session.add(
            Product(
                id="prod-auto-map",
                isin="CH0001341608",
                symbol=None,
                product_name="Auto Map Product",
                provider="Test Provider",
                product_type="ETF",
                asset_class="Aktien",
                currency="CHF",
                is_active=1,
                created_at="2026-03-28T00:00:00.000Z",
                updated_at="2026-03-28T00:00:00.000Z",
            )
        )
        session.commit()

        monkeypatch.setattr(
            review_router_module,
            "preview_openfigi_mapping",
            lambda **kwargs: {
                "source": "openfigi",
                "api_key_used": False,
                "request_job": {"idType": "ID_ISIN", "idValue": kwargs.get("isin")},
                "resolved_from": kwargs.get("context") or {},
                "warning": None,
                "error": None,
                "candidates": [
                    {
                        "figi": "BBG000BLNNH6",
                        "ticker": "UBSG",
                        "name": "Auto Map Product",
                        "exch_code": "SW",
                        "composite_figi": "BBG000BLNNH6",
                        "share_class_figi": "BBG001S5S399",
                        "security_type": "Common Stock",
                        "security_type2": "Common Stock",
                        "market_sector": "Equity",
                        "security_description": "UBSG",
                    }
                ],
            },
        )

        result = auto_apply_product_id_mappings(
            body=ProductIdMappingBatchApplyRequest(limit=10, dry_run=False),
            db=session,
            current_user=advisor_user,
        )
        stored = session.query(Product).filter(Product.id == "prod-auto-map").one()

    assert result["processed"] == 1
    assert result["applied"] == 1
    assert stored.symbol == "UBSG"
    assert stored.figi == "BBG000BLNNH6"
    assert stored.mapping_provider == "openfigi"


def test_auto_apply_eodhd_reference_enriches_products(session_factory, advisor_user, monkeypatch):
    import routers.review as review_router_module

    with session_factory() as session:
        session.add(
            Product(
                id="prod-auto-ref",
                isin="CH0001341608",
                symbol="UBSG",
                product_name="Auto Ref Product",
                provider="Test Provider",
                product_type="ETF",
                asset_class="Aktien",
                currency="CHF",
                is_active=1,
                created_at="2026-03-28T00:00:00.000Z",
                updated_at="2026-03-28T00:00:00.000Z",
            )
        )
        session.commit()

        monkeypatch.setattr(
            review_router_module,
            "preview_eodhd_reference",
            lambda **kwargs: {
                "source": "eodhd",
                "api_key_used": True,
                "query_used": {"type": "symbol", "value": kwargs.get("symbol")},
                "resolved_from": kwargs.get("context") or {},
                "warning": None,
                "candidates": [
                    {
                        "symbol": "UBSG",
                        "exchange_code": "SW",
                        "name": "UBS ETF Product",
                        "instrument_type": "ETF",
                        "country": "CH",
                        "currency": "CHF",
                        "isin": "CH0001341608",
                        "match_score": 90,
                    }
                ],
            },
        )

        result = auto_apply_product_reference_data(
            body=ProductReferenceBatchApplyRequest(limit=10, dry_run=False, overwrite_name=True),
            db=session,
            current_user=advisor_user,
        )
        stored = session.query(Product).filter(Product.id == "prod-auto-ref").one()

    assert result["processed"] == 1
    assert result["applied"] == 1
    assert stored.reference_data_provider == "eodhd"
    assert stored.reference_data_refreshed_at is not None
    assert stored.exchange_code == "SW"
    assert stored.product_name == "UBS ETF Product"


def test_auto_apply_openfigi_mapping_isolates_persist_failures_per_product(session_factory, advisor_user, monkeypatch):
    import routers.review as review_router_module

    with session_factory() as session:
        session.add_all(
            [
                Product(
                    id="prod-auto-map-fail",
                    isin="CH0001341608",
                    symbol=None,
                    product_name="Alpha Fail Product",
                    provider="Test Provider",
                    product_type="ETF",
                    asset_class="Aktien",
                    currency="CHF",
                    is_active=1,
                    created_at="2026-03-28T00:00:00.000Z",
                    updated_at="2026-03-28T00:00:00.000Z",
                ),
                Product(
                    id="prod-auto-map-ok",
                    isin="CH0001341609",
                    symbol=None,
                    product_name="Bravo Success Product",
                    provider="Test Provider",
                    product_type="ETF",
                    asset_class="Aktien",
                    currency="CHF",
                    is_active=1,
                    created_at="2026-03-28T00:00:00.000Z",
                    updated_at="2026-03-28T00:00:00.000Z",
                ),
            ]
        )
        session.commit()

        monkeypatch.setattr(
            review_router_module,
            "preview_openfigi_mapping",
            lambda **kwargs: {
                "source": "openfigi",
                "api_key_used": False,
                "request_job": {"idType": "ID_ISIN", "idValue": kwargs.get("isin")},
                "resolved_from": kwargs.get("context") or {},
                "warning": None,
                "error": None,
                "candidates": [
                    {
                        "figi": "BBG000FAIL1" if (kwargs.get("context") or {}).get("product_id") == "prod-auto-map-fail" else "BBG000OK0001",
                        "ticker": "FAIL" if (kwargs.get("context") or {}).get("product_id") == "prod-auto-map-fail" else "SUCCESS",
                        "name": "Auto Map Product",
                        "exch_code": "SW",
                        "composite_figi": "BBG000COMP",
                        "share_class_figi": "BBG000SHARE",
                        "security_type": "Common Stock",
                        "security_type2": "Common Stock",
                        "market_sector": "Equity",
                        "security_description": "AUTO",
                    }
                ],
            },
        )
        original_log = review_router_module.log

        def flaky_log(db, **kwargs):
            if kwargs.get("record_id") == "prod-auto-map-fail":
                raise RuntimeError("audit log blocked")
            return original_log(db, **kwargs)

        monkeypatch.setattr(review_router_module, "log", flaky_log)

        result = auto_apply_product_id_mappings(
            body=ProductIdMappingBatchApplyRequest(limit=10, dry_run=False),
            db=session,
            current_user=advisor_user,
        )
        failed = session.query(Product).filter(Product.id == "prod-auto-map-fail").one()
        succeeded = session.query(Product).filter(Product.id == "prod-auto-map-ok").one()

    assert result["processed"] == 2
    assert result["applied"] == 1
    assert result["failed"] == 1
    assert [item["status"] for item in result["items"]] == ["failed", "applied"]
    assert "DB-Fehler beim Speichern" in result["items"][0]["detail"]
    assert failed.symbol is None
    assert failed.figi is None
    assert failed.mapping_provider is None
    assert succeeded.symbol == "SUCCESS"
    assert succeeded.figi == "BBG000OK0001"
    assert succeeded.mapping_provider == "openfigi"


def test_auto_apply_eodhd_reference_isolates_persist_failures_per_product(session_factory, advisor_user, monkeypatch):
    import routers.review as review_router_module

    with session_factory() as session:
        session.add_all(
            [
                Product(
                    id="prod-auto-ref-fail",
                    isin="CH0001341610",
                    symbol="FAIL",
                    product_name="Alpha Fail Ref Product",
                    provider="Test Provider",
                    product_type="ETF",
                    asset_class="Aktien",
                    currency="CHF",
                    is_active=1,
                    created_at="2026-03-28T00:00:00.000Z",
                    updated_at="2026-03-28T00:00:00.000Z",
                ),
                Product(
                    id="prod-auto-ref-ok",
                    isin="CH0001341611",
                    symbol="GOOD",
                    product_name="Bravo Success Ref Product",
                    provider="Test Provider",
                    product_type="ETF",
                    asset_class="Aktien",
                    currency="CHF",
                    is_active=1,
                    created_at="2026-03-28T00:00:00.000Z",
                    updated_at="2026-03-28T00:00:00.000Z",
                ),
            ]
        )
        session.commit()

        monkeypatch.setattr(
            review_router_module,
            "preview_eodhd_reference",
            lambda **kwargs: {
                "source": "eodhd",
                "api_key_used": True,
                "query_used": {"type": "symbol", "value": kwargs.get("symbol")},
                "resolved_from": kwargs.get("context") or {},
                "warning": None,
                "candidates": [
                    {
                        "symbol": kwargs.get("symbol"),
                        "exchange_code": "SW",
                        "name": "Blocked Ref Product" if (kwargs.get("context") or {}).get("product_id") == "prod-auto-ref-fail" else "Healthy Ref Product",
                        "instrument_type": "ETF",
                        "country": "CH",
                        "currency": "CHF",
                        "isin": kwargs.get("isin"),
                        "match_score": 90,
                    }
                ],
            },
        )
        original_log = review_router_module.log

        def flaky_log(db, **kwargs):
            if kwargs.get("record_id") == "prod-auto-ref-fail":
                raise RuntimeError("audit log blocked")
            return original_log(db, **kwargs)

        monkeypatch.setattr(review_router_module, "log", flaky_log)

        result = auto_apply_product_reference_data(
            body=ProductReferenceBatchApplyRequest(limit=10, dry_run=False, overwrite_name=True),
            db=session,
            current_user=advisor_user,
        )
        failed = session.query(Product).filter(Product.id == "prod-auto-ref-fail").one()
        succeeded = session.query(Product).filter(Product.id == "prod-auto-ref-ok").one()

    assert result["processed"] == 2
    assert result["applied"] == 1
    assert result["failed"] == 1
    assert [item["status"] for item in result["items"]] == ["failed", "applied"]
    assert "DB-Fehler beim Speichern" in result["items"][0]["detail"]
    assert failed.reference_data_provider is None
    assert failed.reference_data_refreshed_at is None
    assert failed.exchange_code is None
    assert failed.product_name == "Alpha Fail Ref Product"
    assert succeeded.reference_data_provider == "eodhd"
    assert succeeded.reference_data_refreshed_at is not None
    assert succeeded.exchange_code == "SW"
    assert succeeded.product_name == "Healthy Ref Product"


def test_runtime_reference_data_house_matrix_rows_are_self_consistent(session_factory, advisor_user):
    seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        ensure_runtime_reference_data(session, advisor_user.id)
        entries = session.query(HouseMatrix).order_by(HouseMatrix.score_from.asc()).all()

    # CERT-PRODUCT-ELIGIBILITY-001 (2026-10-10, Befund B): "Defensiv" ist
    # jetzt 2 Zeilen (Score 3 und 4 getrennt) statt 1.
    assert len(entries) == 7
    covered_scores = []
    for entry in entries:
        target_total = (
            int(entry.liq_target_bps or 0)
            + int(entry.bonds_target_bps or 0)
            + int(entry.equity_target_bps or 0)
            + int(entry.real_estate_target_bps or 0)
            + int(entry.alt_target_bps or 0)
        )
        assert target_total == 10000
        assert 0 <= int(entry.max_risky_fraction_bps or 0) <= 10000
        assert int(entry.equity_minimum_bps or 0) <= int(entry.equity_max_bps or 0)
        assert entry.profile_name in ALLOWED_HOUSE_MATRIX_PROFILES
        covered_scores.extend(range(int(entry.score_from), int(entry.score_to) + 1))
    assert sorted(covered_scores) == list(range(1, 11))


def test_runtime_reference_data_matches_fachlogik_tables(session_factory, advisor_user):
    seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        _, cma = ensure_runtime_reference_data(session, advisor_user.id)
        growth = session.query(HouseMatrix).filter(HouseMatrix.score_from == 7, HouseMatrix.score_to == 8).one()
        equities = session.query(HouseMatrix).filter(HouseMatrix.score_from == 10, HouseMatrix.score_to == 10).one()
        blocks = {
            (row.asset_class, row.sub_asset_class): row
            for row in session.query(BuildingBlock).all()
        }
        inflation_path = json.loads(cma.inflation_path_json or "{}")

    assert growth.profile_name == "Wachstumsorientiert"
    assert int(growth.equity_target_bps) == 6800
    assert int(growth.equity_minimum_bps) == 6000
    assert int(growth.max_risky_fraction_bps) == 8000
    assert int(equities.equity_target_bps) == 9000
    assert int(equities.equity_max_bps) == 9500
    assert int(equities.max_risky_fraction_bps) == 10000
    assert int(blocks[("Aktien", "Aktien Schweiz")].risky_fraction_bps) == 7000
    assert int(blocks[("Immobilien", "Immobilien Schweiz")].risky_fraction_bps) == 5000
    assert int(blocks[("Alternative", "Gold / Rohstoffe")].risky_fraction_bps) == 8000
    assert int(blocks[("Obligationen", "Obligationen High Yield")].risky_fraction_bps) == 5000
    assert inflation_path["2026"] == 50
    assert inflation_path["2035"] == 70
    assert inflation_path["2040"] == 110


def test_risk_assessment_runtime_endpoint_logic_returns_scored_payload(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        result = create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.mandate_id == mandate_id
    assert result.risk_willingness_score_x10 == 100
    assert result.final_score_x10 == 100
    assert result.final_profile == "Aktien"


def test_risk_assessment_fzk_caps_final_score_before_persisting(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        mandate.mandate_type = "FZK"
        session.commit()

        result = create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.final_score_x10 == 75
    assert result.final_profile == "Wachstumsorientiert"


def test_risk_assessment_current_includes_raw_points_and_answers(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=3,
        q_obligations_points=0,
        q_savings_points=9,
        q_wealth_points=6,
        investment_horizon_label="8 bis 11 Jahre",
        investment_horizon_years=9,
        q_investment_goal_points=3,
        q_risk_preference_points=3,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(income=3, oblig=4, savings=3, wealth=2, horizon=4, goal=2, pref=2, behav=3),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        current = get_current_risk_assessment(
            mandate_id=mandate_id,
            db=session,
            current_user=advisor_user,
        )

    assert current.q_income_points == 3
    assert current.q_obligations_points == 0
    assert current.q_savings_points == 9
    assert current.q_wealth_points == 6
    assert current.q_investment_goal_points == 3
    assert current.q_risk_preference_points == 3
    assert current.q_risk_behavior_points == 4
    assert [answer.question_number for answer in current.answers] == list(range(1, 12))
    assert current.answers[0].answer_label.startswith("Finanzdienstleistungen:")
    # O-2: Antwortpunkte == Score-Feld (q_risk_behavior_points).
    assert current.answers[-1].answer_points == 4


def test_generate_target_allocation_requires_complete_risk_questionnaire(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=[],
    )

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc:
            create_risk_assessment(
                request=_FakeSignRequest(),
                mandate_id=mandate_id,
                body=payload,
                db=session,
                current_user=advisor_user,
            )
    assert exc.value.status_code == 422
    assert "Risikoprofil unvollstaendig" in str(exc.value.detail)


def test_foundation_example_case_is_generation_ready_and_idempotent(session_factory, advisor_user):
    with session_factory() as session:
        session.add(
            User(
                id=advisor_user.id,
                username=advisor_user.username,
                password_hash=advisor_user.password_hash,
                full_name=advisor_user.full_name,
                role=advisor_user.role,
                is_active=advisor_user.is_active,
                created_at=advisor_user.created_at,
                updated_at=advisor_user.updated_at,
            )
        )
        session.commit()

        first = upsert_foundation_example_case(session, advisor_user)
        session.commit()
        second = upsert_foundation_example_case(session, advisor_user)
        session.commit()

        example_client = session.query(Client).filter(Client.client_number == FOUNDATION_CLIENT_NUMBER).one()
        example_mandate = session.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one()
        positions = session.query(WealthPosition).filter(WealthPosition.client_id == example_client.id).all()
        cashflows = session.query(Cashflow).filter(Cashflow.client_id == example_client.id).all()
        goals = session.query(Goal).filter(Goal.mandate_id == example_mandate.id).all()
        assessment = session.query(RiskAssessment).filter(RiskAssessment.mandate_id == example_mandate.id).one()
        allocations = session.query(TargetAllocation).filter(TargetAllocation.mandate_id == example_mandate.id).all()
        recommendation_runs = session.query(RecommendationRun).filter(RecommendationRun.mandate_id == example_mandate.id).all()
        system_triggers = session.query(ReviewTrigger).filter(
            ReviewTrigger.mandate_id == example_mandate.id,
            ReviewTrigger.is_system == 1,
        ).all()

    assert first["positions_count"] == 6
    assert first["cashflows_count"] == 7
    assert first["goals_count"] == 4
    assert first["risk_profile"] == "Wachstumsorientiert"
    assert first["advisory_wealth_rappen"] < first["total_wealth_rappen"]
    assert first["annual_net_cashflow_rappen"] > 0
    assert first["house_matrix_profile"] == "Wachstumsorientiert"
    assert first["monte_carlo_simulations"] >= 250
    assert 0 <= first["target_downside_probability_pct"] <= 100
    # A-3: der Faecher laeuft auf dem Plan-Scope (mit Zielabfluessen). Im Demo-
    # Fall sind die Ziele finanziert (Ferienhaus 100 %, Pensionsbruecke 84 %),
    # danach zehren die laufenden Ausgabenueberschuesse das Vermoegen im Median
    # bis 2049 auf -- der Endwert darf deshalb negativ sein (vorher ``> 0``).
    # Auflage Abnahme 15.12.: statt des Typs wird der Wert geprueft. Endwert
    # (Median des Faechers) und Verlustrisiko (Anteil der Verlaeufe unter dem
    # Startwert) stammen aus denselben Pfaden: liegt der Median unter dem
    # Startwert, liegt mindestens die Haelfte der Verlaeufe darunter -- und
    # umgekehrt. Vorher las das Verlustrisiko den Pfad ohne Zielabfluesse.
    terminal_p50 = first["target_terminal_p50_rappen"]
    start_wealth = first["advisory_wealth_rappen"]
    assert -20 * start_wealth < terminal_p50 < 200 * start_wealth
    if terminal_p50 < start_wealth:
        assert first["target_downside_probability_pct"] >= 50, first
    else:
        assert first["target_downside_probability_pct"] <= 50, first
    assert first["goal_score_weighted_pct"] > 0
    assert first["projection_end_year"] >= date.today().year
    assert 0 <= first["market_data_fresh_coverage_pct"] <= 100
    assert first["market_data_missing_price_count"] >= 0
    assert second["client_id"] == example_client.id
    assert second["mandate_id"] == example_mandate.id
    assert len(positions) == 6
    assert len(cashflows) == 7
    assert len(goals) == 4
    assert assessment.final_profile == "Wachstumsorientiert"
    assert any((cf.label or "") == "3a Kapitalbezug" and str(cf.frequency) == "einmalig" for cf in cashflows)
    assert len(allocations) == 1
    assert len(recommendation_runs) == 1
    assert len(system_triggers) >= 2


def test_default_products_match_live_schema_constraints(session_factory, advisor_user):
    seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        ensure_default_products(session)
        products = session.query(Product).all()

    assert products
    for product in products:
        assert product.product_type in ALLOWED_PRODUCT_TYPES
        assert product.asset_class in ALLOWED_PRODUCT_ASSET_CLASSES


def test_aligned_reference_price_recalibrates_proxy_regime_switch():
    reference = PriceHistory(
        id="ref-old",
        product_id="prod-1",
        price_date="2026-03-27",
        price_rappen=100000,
        currency="CHF",
        source="yfinance",
        fetched_at="2026-03-27T18:00:00.000Z",
    )
    latest = PriceHistory(
        id="ref-new",
        product_id="prod-1",
        price_date="2026-03-28",
        price_rappen=15288,
        currency="CHF",
        source="stooq",
        fetched_at="2026-03-28T18:00:00.000Z",
    )

    aligned, recalibrated = _aligned_reference_price(reference, latest, "proxy")

    assert recalibrated is True
    assert aligned is latest


def test_default_products_have_runtime_market_profiles(session_factory, advisor_user):
    seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        ensure_default_products(session)
        products = {product.product_name: product for product in session.query(Product).all()}
        quality = summarize_price_quality(session)
        cash_price = fetch_latest_price(products["Kontoguthaben CHF"])

    assert quality["mapping_gap_count"] == 0
    assert quality["direct_lookup_products_count"] >= 2
    assert quality["proxy_lookup_products_count"] >= 1
    assert quality["synthetic_lookup_products_count"] >= 3
    assert cash_price.source == "synthetic_par"
    assert cash_price.price_rappen == 100
    assert cash_price.currency == "CHF"


def test_refresh_all_prices_batches_external_and_synthetic_profiles(session_factory, monkeypatch):
    import pandas as pd
    import price_updater as price_updater_module

    with session_factory() as session:
        session.add_all(
            [
                Product(
                    id="prod-energy",
                    product_name="Musterprodukt Thema Fossile Energie",
                    provider="State Street",
                    product_type="ETF",
                    asset_class="Aktien",
                    sub_asset_class="Thema Fossile Energie",
                    currency="USD",
                    is_active=1,
                    created_at="2026-03-28T00:00:00.000Z",
                    updated_at="2026-03-28T00:00:00.000Z",
                ),
                Product(
                    id="prod-cash",
                    product_name="Kontoguthaben CHF",
                    provider="Hausbank",
                    product_type="Cash",
                    asset_class="Liquiditaet",
                    sub_asset_class="Kontoguthaben",
                    currency="CHF",
                    is_active=1,
                    created_at="2026-03-28T00:00:00.000Z",
                    updated_at="2026-03-28T00:00:00.000Z",
                ),
            ]
        )
        session.commit()

        def fake_download(**kwargs):
            assert kwargs["tickers"] == "XLE"
            index = pd.DatetimeIndex([pd.Timestamp("2026-03-28")])
            columns = pd.MultiIndex.from_tuples([("XLE", "Close")])
            return pd.DataFrame([[91.23]], index=index, columns=columns)

        fake_yf = type("FakeYF", (), {"download": staticmethod(fake_download)})
        monkeypatch.setattr(price_updater_module, "yf", fake_yf)

        summary = refresh_all_prices(session)
        prices = session.query(PriceHistory).order_by(PriceHistory.product_id.asc()).all()

    assert summary["processed"] == 2
    assert summary["failed"] == 0
    assert summary["inserted"] == 2
    assert {row.product_id for row in prices} == {"prod-cash", "prod-energy"}
    assert {row.source for row in prices} == {"synthetic_par", "yfinance"}


def test_refresh_all_prices_reuses_existing_fresh_price_when_provider_fails(session_factory, monkeypatch):
    import pandas as pd
    import price_updater as price_updater_module

    with session_factory() as session:
        session.add(
            Product(
                id="prod-reuse",
                product_name="Musterprodukt Thema Fossile Energie",
                provider="State Street",
                product_type="ETF",
                asset_class="Aktien",
                sub_asset_class="Thema Fossile Energie",
                currency="USD",
                is_active=1,
                created_at="2026-03-28T00:00:00.000Z",
                updated_at="2026-03-28T00:00:00.000Z",
            )
        )
        session.add(
            PriceHistory(
                id="price-reuse",
                product_id="prod-reuse",
                price_date=date.today().isoformat(),
                price_rappen=9123,
                currency="USD",
                source="yfinance",
                fetched_at=date.today().isoformat() + "T12:00:00.000Z",
            )
        )
        session.commit()

        def fake_download(**kwargs):
            return pd.DataFrame()

        fake_yf = type("FakeYF", (), {"download": staticmethod(fake_download)})
        monkeypatch.setattr(price_updater_module, "yf", fake_yf)
        monkeypatch.setattr(price_updater_module, "fetch_stooq_price", lambda symbol, *, currency=None: (_ for _ in ()).throw(ValueError("no fallback")))

        summary = refresh_all_prices(session)
        prices = session.query(PriceHistory).filter(PriceHistory.product_id == "prod-reuse").all()

    assert summary["processed"] == 1
    assert summary["reused_fresh"] == 1
    assert summary["failed"] == 0
    assert summary["unchanged"] == 1
    assert len(prices) == 1


def test_refresh_all_prices_uses_stooq_fallback_for_external_profiles(session_factory, monkeypatch):
    import pandas as pd
    import price_updater as price_updater_module

    with session_factory() as session:
        session.add(
            Product(
                id="prod-stooq",
                product_name="Musterprodukt Thema Fossile Energie",
                provider="State Street",
                product_type="ETF",
                asset_class="Aktien",
                sub_asset_class="Thema Fossile Energie",
                currency="USD",
                is_active=1,
                created_at="2026-03-28T00:00:00.000Z",
                updated_at="2026-03-28T00:00:00.000Z",
            )
        )
        session.commit()

        def fake_download(**kwargs):
            return pd.DataFrame()

        def fake_stooq(symbol, *, currency=None):
            assert symbol == "XLE"
            return price_updater_module.PricePoint(
                price_date="2026-03-27",
                price_rappen=6256,
                currency=(currency or "USD"),
                source="stooq",
            )

        fake_yf = type("FakeYF", (), {"download": staticmethod(fake_download)})
        monkeypatch.setattr(price_updater_module, "yf", fake_yf)
        monkeypatch.setattr(price_updater_module, "fetch_stooq_price", fake_stooq)

        summary = refresh_all_prices(session)
        price = session.query(PriceHistory).filter(PriceHistory.product_id == "prod-stooq").one()

    assert summary["processed"] == 1
    assert summary["failed"] == 0
    assert summary["inserted"] == 1
    assert price.source == "stooq"
    assert price.price_rappen == 6256


def test_stooq_batch_fetch_throttles_between_requests_not_before_first(monkeypatch):
    """Mega-Audit (2026-08-04): der Stooq-Fallback-Batch-Loop feuerte bisher
    eine ungebremste Serie von HTTP-GETs ab -- am staerksten genau dann, wenn
    der PRIMARY-Provider bereits ausfaellt und ALLE Symbole hier landen.
    Diese Pruefung darf NIE real schlafen (time.sleep gemockt)."""
    import price_updater as price_updater_module

    sleep_calls: list[float] = []
    monkeypatch.setattr(price_updater_module.time, "sleep", lambda s: sleep_calls.append(s))
    monkeypatch.setattr(price_updater_module.settings, "stooq_batch_throttle_seconds", 0.3, raising=False)

    def fake_stooq(symbol, *, currency=None):
        return price_updater_module.PricePoint(
            price_date="2026-03-27", price_rappen=1000, currency="USD", source="stooq",
        )

    monkeypatch.setattr(price_updater_module, "fetch_stooq_price", fake_stooq)

    symbols = ["AAA", "BBB", "CCC"]
    resolved, failures = price_updater_module._fetch_stooq_symbol_points(
        symbols, product_by_symbol={},
    )

    assert len(resolved) == 3
    assert failures == {}
    # 3 Symbole -> genau 2 Pausen (keine Pause vor dem ersten Request).
    assert sleep_calls == [0.3, 0.3]


def test_stooq_batch_fetch_throttle_disabled_when_zero(monkeypatch):
    import price_updater as price_updater_module

    sleep_calls: list[float] = []
    monkeypatch.setattr(price_updater_module.time, "sleep", lambda s: sleep_calls.append(s))
    monkeypatch.setattr(price_updater_module.settings, "stooq_batch_throttle_seconds", 0.0, raising=False)

    def fake_stooq(symbol, *, currency=None):
        return price_updater_module.PricePoint(
            price_date="2026-03-27", price_rappen=1000, currency="USD", source="stooq",
        )

    monkeypatch.setattr(price_updater_module, "fetch_stooq_price", fake_stooq)

    price_updater_module._fetch_stooq_symbol_points(["AAA", "BBB"], product_by_symbol={})
    assert sleep_calls == []


def test_delete_cashflow_marks_record_inactive(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            Cashflow(
                id="cf-1",
                client_id=client_id,
                cashflow_type="Expense",
                label="Fixkosten",
                amount_rappen=250000,
                currency="CHF",
                frequency="monatlich",
                nature="wiederkehrend",
                is_inflation_linked=0,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

    with session_factory() as session:
        delete_cashflow(
            client_id=client_id,
            cf_id="cf-1",
            db=session,
            current_user=advisor_user,
        )

    with session_factory() as session:
        cashflow = session.query(Cashflow).filter(Cashflow.id == "cf-1").one()
        assert cashflow.is_active == 0
        assert cashflow.deleted_at is not None


def test_create_cashflow_requires_date_for_one_off(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    payload = CashflowCreate(
        cashflow_type="Income",
        label="3a Auszahlung",
        amount_rappen=35000000,
        frequency="einmalig",
        nature="einmalig",
    )

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            create_cashflow(
                client_id=client_id,
                body=payload,
                db=session,
                current_user=advisor_user,
            )

    assert exc_info.value.status_code == 422
    assert "Datum" in exc_info.value.detail


def test_create_cashflow_normalizes_frequency_aliases(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    cases = [
        ("jaehrlich", "jährlich", None),
        ("halbjaehrlich", "halbjährlich", None),
        ("vierteljaehrlich", "quartalsweise", None),
        ("one-time", "einmalig", "2026-06-30"),
    ]

    with session_factory() as session:
        for idx, (raw_frequency, expected_frequency, event_date) in enumerate(cases, start=1):
            payload = CashflowCreate(
                cashflow_type="Income",
                label=f"Alias {idx}",
                amount_rappen=100000,
                frequency=raw_frequency,
                nature="einmalig" if expected_frequency == "einmalig" else "wiederkehrend",
                valid_from=event_date,
                valid_until=event_date,
            )
            result = create_cashflow(
                client_id=client_id,
                body=payload,
                db=session,
                current_user=advisor_user,
            )
            assert result.frequency == expected_frequency


def test_create_cashflow_persists_capital_withdrawal_metadata(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    payload = CashflowCreate(
        cashflow_type="Income",
        label="3a Kapitalbezug",
        amount_rappen=32000000,
        gross_amount_rappen=35000000,
        tax_amount_rappen=3000000,
        frequency="einmalig",
        nature="einmalig",
        timing_precision="month",
        valid_from="2028-06",
        notes="3a Kapitalbezug",
    )

    with session_factory() as session:
        result = create_cashflow(
            client_id=client_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.amount_rappen == 32000000
    assert result.gross_amount_rappen == 35000000
    assert result.tax_amount_rappen == 3000000
    assert result.frequency == "einmalig"
    assert result.timing_precision == "month"
    assert result.valid_from == "2028-06-01"
    assert result.valid_until == "2028-06-01"


def test_create_cashflow_rejects_net_amount_above_gross(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    payload = CashflowCreate(
        cashflow_type="Income",
        label="FZK Kapitalbezug",
        amount_rappen=36000000,
        gross_amount_rappen=35000000,
        tax_amount_rappen=1000000,
        frequency="einmalig",
        nature="einmalig",
        valid_from="2028-06-30",
        valid_until="2028-06-30",
        notes="FZK Kapitalbezug",
    )

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            create_cashflow(
                client_id=client_id,
                body=payload,
                db=session,
                current_user=advisor_user,
            )

    assert exc_info.value.status_code == 422
    assert "Bruttobetrag" in exc_info.value.detail


def test_create_cashflow_rejects_unreconciled_gross_tax_amount_triple(session_factory, advisor_user):
    """WITHDRAWAL-AMOUNT-001 audit repro: amount=100, gross=350, tax=30 -- 350 - 30 = 320
    != 100. A stored gross/tax pair like this would be presented to the advisor/client as
    validated tax evidence even though it is arithmetically nonsensical relative to the
    only value the model actually projects (amount_rappen)."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    payload = CashflowCreate(
        cashflow_type="Expense",
        label="Unreconciled Kapitalbezug",
        amount_rappen=100,
        gross_amount_rappen=350,
        tax_amount_rappen=30,
        frequency="einmalig",
        nature="einmalig",
        valid_from="2028-06-30",
        valid_until="2028-06-30",
        notes="Audit-Repro WITHDRAWAL-AMOUNT-001",
    )

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            create_cashflow(
                client_id=client_id,
                body=payload,
                db=session,
                current_user=advisor_user,
            )

    assert exc_info.value.status_code == 422
    assert "Bruttobetrag" in exc_info.value.detail
    assert "Kapitalbezugssteuer" in exc_info.value.detail


def test_create_cashflow_accepts_reconciled_gross_tax_amount_triple(session_factory, advisor_user):
    """Consistent triple (gross - tax == amount_rappen) must still be accepted:
    350 - 30 = 320 == amount_rappen."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    payload = CashflowCreate(
        cashflow_type="Expense",
        label="Reconciled Kapitalbezug",
        amount_rappen=320,
        gross_amount_rappen=350,
        tax_amount_rappen=30,
        frequency="einmalig",
        nature="einmalig",
        valid_from="2028-06-30",
        valid_until="2028-06-30",
        notes="Reconciled triple",
    )

    with session_factory() as session:
        result = create_cashflow(
            client_id=client_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.amount_rappen == 320
    assert result.gross_amount_rappen == 350
    assert result.tax_amount_rappen == 30


def test_create_cashflow_amount_only_without_gross_or_tax_still_accepted(session_factory, advisor_user):
    """Regression guard: the common case (only amount_rappen, no gross/tax evidence at
    all) must remain unaffected by the new reconciliation check."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    payload = CashflowCreate(
        cashflow_type="Income",
        label="Plain Cashflow ohne Steuernachweis",
        amount_rappen=100000,
        frequency="monatlich",
        nature="wiederkehrend",
    )

    with session_factory() as session:
        result = create_cashflow(
            client_id=client_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.amount_rappen == 100000
    assert result.gross_amount_rappen is None
    assert result.tax_amount_rappen is None


def test_create_cashflow_gross_without_tax_is_not_treated_as_implicit_zero_tax(session_factory, advisor_user):
    """Edge case decision (WITHDRAWAL-AMOUNT-001 Phase 0): the schema default for an
    omitted tax_amount_rappen is None, not 0 -- so an omitted tax field means "no tax
    evidence provided", not "zero tax". Only gross_amount_rappen is set here, without
    tax_amount_rappen; gross (350) is intentionally NOT equal to amount_rappen (320), i.e.
    this would be rejected by our new reconciliation check if we incorrectly treated the
    missing tax as an implicit 0. It must still pass, governed only by the pre-existing
    'gross must not be smaller than the net amount' check (gross=350 >= amount=320)."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    payload = CashflowCreate(
        cashflow_type="Expense",
        label="Nur Bruttobetrag, keine Steuerangabe",
        amount_rappen=320,
        gross_amount_rappen=350,
        frequency="einmalig",
        nature="einmalig",
        valid_from="2028-06-30",
        valid_until="2028-06-30",
        notes="Gross ohne Tax -- kein voller Abgleich erzwungen",
    )

    with session_factory() as session:
        result = create_cashflow(
            client_id=client_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.amount_rappen == 320
    assert result.gross_amount_rappen == 350
    assert result.tax_amount_rappen is None


def test_update_cashflow_untouched_gross_tax_does_not_retroactively_enforce_reconciliation(session_factory, advisor_user):
    """Code-Review-Nachtrag zu WITHDRAWAL-AMOUNT-001: eine bereits gespeicherte,
    unter der alten (laxeren) Validierung entstandene inkonsistente
    Gross/Steuer/Netto-Kombination darf ein Update, das diese Felder gar nicht
    beruehrt (hier: nur label), nicht retroactiv blockieren -- payload.get(...,
    getattr(existing, ...)) wuerde sonst bei JEDEM kuenftigen Update auf diese
    Zeile die neue Reconciliation-Pruefung gegen die geerbten Altwerte
    auszuloesen."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(Cashflow(
            id="cf-legacy-inconsistent",
            client_id=client_id,
            cashflow_type="Expense",
            label="Alter Kapitalbezug (inkonsistent, vor diesem Fix erfasst)",
            amount_rappen=100,
            gross_amount_rappen=350,
            tax_amount_rappen=30,
            currency="CHF",
            frequency="einmalig",
            nature="einmalig",
            valid_from="2028-06-30",
            valid_until="2028-06-30",
            timing_precision="day",
            is_inflation_linked=0,
            is_active=1,
            created_at="2026-01-01T00:00:00.000Z",
            updated_at="2026-01-01T00:00:00.000Z",
        ))
        session.commit()

    with session_factory() as session:
        result = update_cashflow(
            client_id=client_id,
            cf_id="cf-legacy-inconsistent",
            body=CashflowUpdate(label="Umbenannt, Gross/Steuer nicht angefasst"),
            db=session,
            current_user=advisor_user,
        )

    assert result.label == "Umbenannt, Gross/Steuer nicht angefasst"
    assert result.amount_rappen == 100
    assert result.gross_amount_rappen == 350
    assert result.tax_amount_rappen == 30


def test_update_cashflow_touching_gross_still_enforces_reconciliation(session_factory, advisor_user):
    """Regressionsguard zum vorigen Test: sobald die aktuelle Anfrage
    tatsaechlich gross_amount_rappen oder tax_amount_rappen setzt, muss die
    Reconciliation weiterhin greifen."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(Cashflow(
            id="cf-legacy-inconsistent-2",
            client_id=client_id,
            cashflow_type="Expense",
            label="Alter Kapitalbezug",
            amount_rappen=100,
            gross_amount_rappen=350,
            tax_amount_rappen=30,
            currency="CHF",
            frequency="einmalig",
            nature="einmalig",
            valid_from="2028-06-30",
            valid_until="2028-06-30",
            timing_precision="day",
            is_inflation_linked=0,
            is_active=1,
            created_at="2026-01-01T00:00:00.000Z",
            updated_at="2026-01-01T00:00:00.000Z",
        ))
        session.commit()

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            update_cashflow(
                client_id=client_id,
                cf_id="cf-legacy-inconsistent-2",
                body=CashflowUpdate(gross_amount_rappen=360),
                db=session,
                current_user=advisor_user,
            )

    assert exc_info.value.status_code == 422
    assert "Bruttobetrag" in exc_info.value.detail


# Fester Bewertungsstichtag fuer die auf 2026 datierten Cashflow-Fixtures
# (entspricht ihrem created_at).
_CASHFLOW_FIXTURE_AS_OF = date(2026, 3, 27)


def test_cashflow_summary_counts_only_current_year_cashflows(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)
    current_year = "2026-01-01"

    with session_factory() as session:
        session.add_all(
            [
                Cashflow(
                    id="cf-income-ended",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Alter Lohn",
                    amount_rappen=1000000,
                    currency="CHF",
                    frequency="monatlich",
                    nature="wiederkehrend",
                    valid_until="2025-12-31",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="cf-income-active",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Lohn aktuell",
                    amount_rappen=1200000,
                    currency="CHF",
                    frequency="monatlich",
                    nature="wiederkehrend",
                    valid_from=current_year,
                    valid_until="2032-12-31",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="cf-income-future",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="3a später",
                    amount_rappen=35000000,
                    currency="CHF",
                    frequency="einmalig",
                    nature="einmalig",
                    valid_from="2028-06-30",
                    valid_until="2028-06-30",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="cf-expense-active",
                    client_id=client_id,
                    cashflow_type="Expense",
                    label="Fixkosten",
                    amount_rappen=400000,
                    currency="CHF",
                    frequency="monatlich",
                    nature="wiederkehrend",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
            ]
        )
        session.commit()
        # Die Fixture-Daten sind fest auf 2026 datiert (Lohn ab 2026, Altlohn bis
        # 2025, 3a 2028). Das Summary-Jahr bezieht der Produktcode ueber
        # ``services.valuation_clock`` (ausserhalb eines Laufs die Wanduhr) --
        # ohne festen Stichtag waere der Test nur im Kalenderjahr 2026 gruen.
        with bound_valuation_date(_CASHFLOW_FIXTURE_AS_OF):
            summary = cashflow_summary(client_id=client_id, db=session, current_user=advisor_user)

    assert summary.summary_year == 2026
    assert summary.total_income_rappen == 14400000
    assert summary.total_expense_rappen == 4800000
    assert summary.surplus_rappen == 9600000


def test_cashflow_summary_applies_occurrence_count_by_frequency(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)
    current_year = date.today().year
    start_of_year = f"{current_year}-01-01"
    one_off_date = f"{current_year}-06-30"

    with session_factory() as session:
        session.add_all(
            [
                Cashflow(
                    id="cf-monthly",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Monatlich",
                    amount_rappen=10000,
                    currency="CHF",
                    frequency="monatlich",
                    nature="wiederkehrend",
                    valid_from=start_of_year,
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="cf-quarterly",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Vierteljährlich",
                    amount_rappen=10000,
                    currency="CHF",
                    frequency="quartalsweise",
                    nature="wiederkehrend",
                    valid_from=start_of_year,
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="cf-semiannual",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Halbjährlich",
                    amount_rappen=10000,
                    currency="CHF",
                    frequency="halbjährlich",
                    nature="wiederkehrend",
                    valid_from=start_of_year,
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="cf-annual",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Jährlich",
                    amount_rappen=10000,
                    currency="CHF",
                    frequency="jährlich",
                    nature="wiederkehrend",
                    valid_from=start_of_year,
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="cf-once",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Einmalig",
                    amount_rappen=50000,
                    currency="CHF",
                    frequency="einmalig",
                    nature="einmalig",
                    valid_from=one_off_date,
                    valid_until=one_off_date,
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
            ]
        )
        session.commit()
        summary = cashflow_summary(client_id=client_id, db=session, current_user=advisor_user)

    assert summary.total_income_rappen == 240000
    assert summary.total_expense_rappen == 0
    assert summary.surplus_rappen == 240000


def test_create_goal_derives_horizon_and_frequency_from_timing_fields(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    current_year = date.today().year

    payload = GoalCreate(
        goal_family="Cashflow",
        goal_type="Wiederkehrende_Ausgabe",
        label="Ausbildung Kind",
        rank=1,
        goal_scope="Beratungsvermögen",
        value_mode="nominal",
        target_amount_rappen=300000,
        start_date=f"{current_year + 4}-08-01",
        is_ongoing=True,
        frequency="monatlich",
        hardness="Hart",
    )

    with session_factory() as session:
        result = create_goal(
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.frequency == "monatlich"
    assert result.is_ongoing == 1
    assert result.start_date == f"{current_year + 4}-08-01"
    # Deterministisch statt Magic-Number: der Horizont wird per _goal_horizon_from_date
    # aus dem Start-/Zieldatum abgeleitet (ceil der Tages-Differenz zu heute). Ein
    # hartkodierter Wert war zeitabhaengig-flaky (kippt je nach heutigem Monat).
    assert result.horizon_years == _goal_horizon_from_date(date(current_year + 4, 8, 1))


def test_planning_assumptions_ui_get_and_put_support_inflation_bps(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        empty = get_planning_assumptions_ui(
            mandate_id=mandate_id,
            db=session,
            current_user=advisor_user,
        )
        assert empty["inflation_assumption_bps"] is None

        saved = upsert_planning_assumptions(
            mandate_id=mandate_id,
            body=PlanningAssumptionCreate(inflation_assumption_bps=150),
            db=session,
            current_user=advisor_user,
        )
        assert saved["ok"] is True
        assert saved["inflation_assumption_bps"] == 150

        loaded = get_planning_assumptions_ui(
            mandate_id=mandate_id,
            db=session,
            current_user=advisor_user,
        )
        assert loaded["inflation_assumption_bps"] == 150


def test_upsert_planning_assumptions_creates_new_version_and_preserves_existing_values(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        upsert_planning_assumptions(
            mandate_id=mandate_id,
            body=PlanningAssumptionCreate(inflation_assumption_bps=150, notes="Basis"),
            db=session,
            current_user=advisor_user,
        )
        saved = upsert_planning_assumptions(
            mandate_id=mandate_id,
            body=PlanningAssumptionCreate(pension_indexation_bps=120),
            db=session,
            current_user=advisor_user,
        )
        rows = session.query(PlanningAssumption).filter(
            PlanningAssumption.mandate_id == mandate_id
        ).order_by(PlanningAssumption.version.asc()).all()

    assert saved["ok"] is True
    assert len(rows) == 2
    assert rows[0].is_current == 0
    assert rows[0].valid_to == date.today().isoformat()
    assert rows[1].is_current == 1
    assert rows[1].supersedes_id == rows[0].id
    assert rows[1].inflation_assumption_bps == 150
    assert rows[1].pension_indexation_bps == 120
    assert rows[1].notes == "Basis"


def test_list_wealth_positions_excludes_inactive_positions(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add_all(
            [
                WealthPosition(
                    id="wealth-active",
                    client_id=client_id,
                    label="Aktives Depot",
                    position_type="Depot",
                    assignment="Beratungsvermögen",
                    current_value_rappen=1000000,
                    currency="CHF",
                    alloc_equities_bps=10000,
                    alloc_bonds_bps=0,
                    alloc_real_estate_bps=0,
                    alloc_liquidity_bps=0,
                    alloc_alternatives_bps=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                WealthPosition(
                    id="wealth-inactive",
                    client_id=client_id,
                    label="Archiviertes Depot",
                    position_type="Depot",
                    assignment="Beratungsvermögen",
                    current_value_rappen=500000,
                    currency="CHF",
                    alloc_equities_bps=10000,
                    alloc_bonds_bps=0,
                    alloc_real_estate_bps=0,
                    alloc_liquidity_bps=0,
                    alloc_alternatives_bps=0,
                    is_active=0,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
            ]
        )
        session.commit()
        positions = list_wealth_positions(
            client_id=client_id,
            db=session,
            current_user=advisor_user,
        )

    assert [position.id for position in positions] == ["wealth-active"]


def test_update_wealth_position_allows_clearing_nullable_fields(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            WealthPosition(
                id="wealth-clearable",
                client_id=client_id,
                label="Depot mit Notiz",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=1000000,
                currency="CHF",
                depot_account_number="DEP-123",
                notes="Bitte löschen",
                alloc_equities_bps=10000,
                alloc_bonds_bps=0,
                alloc_real_estate_bps=0,
                alloc_liquidity_bps=0,
                alloc_alternatives_bps=0,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        updated = update_wealth_position(
            client_id=client_id,
            wp_id="wealth-clearable",
            body=WealthPositionUpdate(notes=None, depot_account_number=None),
            db=session,
            current_user=advisor_user,
        )

    assert updated.notes is None
    assert updated.depot_account_number is None


def test_get_current_allocation_payload_returns_404_without_creating_runtime_reference_data(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    assessment_payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=assessment_payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            OptimizerPolicy(
                id="policy-archived",
                policy_name="Archiviert",
                version=1,
                is_current=0,
                valid_from="2026-01-01",
                optimizer_engine="goal_based_v1",
                max_real_estate_bps=2000,
                max_alternatives_bps=1000,
                min_liquidity_bps=0,
                allow_other_assets_for_goals=1,
                created_by=advisor_user.id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add(
            TargetAllocation(
                id="target-allocation-no-runtime",
                mandate_id=mandate_id,
                version=1,
                is_current=1,
                target_equities_bps=6000,
                target_bonds_bps=3000,
                target_real_estate_bps=0,
                target_alternatives_bps=0,
                target_liquidity_bps=1000,
                band_equities_min_bps=5000,
                band_equities_max_bps=7000,
                band_bonds_min_bps=2000,
                band_bonds_max_bps=4000,
                band_real_estate_min_bps=0,
                band_real_estate_max_bps=1000,
                band_alternatives_min_bps=0,
                band_alternatives_max_bps=1000,
                band_liquidity_min_bps=0,
                band_liquidity_max_bps=2000,
                policy_id="policy-archived",
                set_by=advisor_user.id,
                set_at="2026-03-27T00:00:00.000Z",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        with pytest.raises(HTTPException) as exc:
            get_current_allocation_payload(
                mandate_id=mandate_id,
                db=session,
                current_user=advisor_user,
            )

        current_policy_count = session.query(OptimizerPolicy).filter(
            OptimizerPolicy.is_current == 1
        ).count()
        current_cma_count = session.query(CapitalMarketAssumption).filter(
            CapitalMarketAssumption.is_current == 1,
            CapitalMarketAssumption.deleted_at.is_(None),
        ).count()

    assert exc.value.status_code == 404
    assert current_policy_count == 0
    assert current_cma_count == 0


def test_create_target_allocation_rejects_archived_policy(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            OptimizerPolicy(
                id="policy-inactive",
                policy_name="Inaktiv",
                version=1,
                is_current=0,
                valid_from="2026-01-01",
                optimizer_engine="goal_based_v1",
                max_real_estate_bps=2000,
                max_alternatives_bps=1000,
                min_liquidity_bps=0,
                allow_other_assets_for_goals=1,
                created_by=advisor_user.id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        with pytest.raises(HTTPException) as exc:
            create_target_allocation(
                request=_FakeSignRequest(),
                mandate_id=mandate_id,
                body=TargetAllocationCreate(
                    target_equities_bps=6000,
                    target_bonds_bps=3000,
                    target_real_estate_bps=0,
                    target_alternatives_bps=0,
                    target_liquidity_bps=1000,
                    band_equities_min_bps=5000,
                    band_equities_max_bps=7000,
                    band_bonds_min_bps=2000,
                    band_bonds_max_bps=4000,
                    band_real_estate_min_bps=0,
                    band_real_estate_max_bps=1000,
                    band_alternatives_min_bps=0,
                    band_alternatives_max_bps=1000,
                    band_liquidity_min_bps=0,
                    band_liquidity_max_bps=2000,
                    policy_id="policy-inactive",
                    override_reason="Kunde wuenscht nach Beratungsgespraech eine angepasste Gewichtung der Anlageklassen.",
                ),
                db=session,
                current_user=advisor_user,
            )

    assert exc.value.status_code == 404


def test_create_target_allocation_requires_strategy_ready_assessment(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            OptimizerPolicy(
                id="policy-current",
                policy_name="Aktiv",
                version=1,
                is_current=1,
                valid_from="2026-01-01",
                optimizer_engine="goal_based_v1",
                max_real_estate_bps=2000,
                max_alternatives_bps=1000,
                min_liquidity_bps=0,
                allow_other_assets_for_goals=1,
                created_by=advisor_user.id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        with pytest.raises(HTTPException) as exc:
            create_target_allocation(
                request=_FakeSignRequest(),
                mandate_id=mandate_id,
                body=TargetAllocationCreate(
                    target_equities_bps=6000,
                    target_bonds_bps=3000,
                    target_real_estate_bps=0,
                    target_alternatives_bps=0,
                    target_liquidity_bps=1000,
                    band_equities_min_bps=5000,
                    band_equities_max_bps=7000,
                    band_bonds_min_bps=2000,
                    band_bonds_max_bps=4000,
                    band_real_estate_min_bps=0,
                    band_real_estate_max_bps=1000,
                    band_alternatives_min_bps=0,
                    band_alternatives_max_bps=1000,
                    band_liquidity_min_bps=0,
                    band_liquidity_max_bps=2000,
                    policy_id="policy-current",
                    override_reason="Kunde wuenscht nach Beratungsgespraech eine angepasste Gewichtung der Anlageklassen.",
                ),
                db=session,
                current_user=advisor_user,
            )

    assert exc.value.status_code == 409


def test_update_cma_preserves_existing_optional_fields_when_omitted(session_factory, advisor_user):
    with session_factory() as session:
        session.add(
            User(
                id=advisor_user.id,
                username=advisor_user.username,
                password_hash=advisor_user.password_hash,
                full_name=advisor_user.full_name,
                role=advisor_user.role,
                is_active=advisor_user.is_active,
                created_at=advisor_user.created_at,
                updated_at=advisor_user.updated_at,
            )
        )
        session.add(
            CapitalMarketAssumption(
                id="cma-existing",
                assumption_set_name="Basis",
                version=1,
                valid_from="2026-01-01",
                is_current=1,
                equity_ch_return_bps=620,
                sub_asset_class_assumptions_json='{"Aktien Schweiz":{"expected_return_bps":650}}',
                created_by=advisor_user.id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        updated = update_cma(
            body=CapitalMarketAssumptionCreate(
                valid_from="2026-04-21",
                equity_ch_return_bps=800,
            ),
            request=_FakeSignRequest(),
            db=session,
            current_user=advisor_user,
        )
        previous = session.query(CapitalMarketAssumption).filter(
            CapitalMarketAssumption.id == "cma-existing"
        ).one()

    assert previous.is_current == 0
    assert updated.version == 2
    assert updated.equity_ch_return_bps == 800
    assert updated.sub_asset_class_assumptions_json == '{"Aktien Schweiz":{"expected_return_bps":650}}'


def test_create_goal_uses_target_date_for_one_off_goal(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    current_year = date.today().year

    payload = GoalCreate(
        goal_family="Cashflow",
        goal_type="Einmalige_Ausgabe",
        label="Eigenheim Kauf",
        rank=1,
        goal_scope="Beratungsvermögen",
        value_mode="nominal",
        target_amount_rappen=15000000,
        target_date=f"{current_year + 2}-06-30",
        hardness="Hart",
    )

    with session_factory() as session:
        result = create_goal(
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.frequency is None
    assert result.is_ongoing == 0
    assert result.start_date == f"{current_year + 2}-06-30"
    # Deterministisch: Horizont aus dem Zieldatum abgeleitet (ceil Tages-Differenz),
    # nicht hartkodiert — sonst zeitabhaengig-flaky (kippt je nach heutigem Monat).
    assert result.horizon_years == _goal_horizon_from_date(date(current_year + 2, 6, 30))


def test_create_wealth_position_rejects_free_text_mortgage_link(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    payload = WealthPositionCreate(
        label="Hypothek Eigenheim",
        position_type="Hypothek",
        assignment="Verbindlichkeit",
        current_value_rappen=78000000,
        mortgage_bank="UBS",
        mortgage_type="Festhypothek",
        mortgage_linked_property_id="Eigentumswohnung Zürich",
    )

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            create_wealth_position(
                client_id=client_id,
                body=payload,
                db=session,
                current_user=advisor_user,
            )

    assert exc_info.value.status_code == 422
    assert "Immobilien-Position" in exc_info.value.detail


def test_create_wealth_position_accepts_valid_mortgage_property_link(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            WealthPosition(
                id="property-1",
                client_id=client_id,
                label="Eigentumswohnung Zürich",
                position_type="Immobilien",
                assignment="Anderes Vermögen",
                current_value_rappen=120000000,
                currency="CHF",
                property_usage="Selbstgenutzt",
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

    payload = WealthPositionCreate(
        label="Hypothek Eigenheim",
        position_type="Hypothek",
        assignment="Verbindlichkeit",
        current_value_rappen=78000000,
        mortgage_bank="UBS",
        mortgage_type="Festhypothek",
        mortgage_linked_property_id="property-1",
    )

    with session_factory() as session:
        result = create_wealth_position(
            client_id=client_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    assert result.client_id == client_id
    assert result.mortgage_linked_property_id == "property-1"


@pytest.mark.usefixtures("property_advanced_mechanics_enabled")  # K1: dormante Mechanik
def test_update_wealth_position_rejects_extreme_property_return_using_db_position_type(
    session_factory, advisor_user,
):
    """PROPERTY-RISK-MODEL-001: WealthPositionUpdate kennt position_type
    nicht (unveraenderlich); der Router muss die Domain-Grenze trotzdem mit
    dem bestehenden position_type aus der DB durchsetzen. Audit-Repro:
    100_000 bps (1000%) wurde bislang klaglos akzeptiert."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            WealthPosition(
                id="property-risk-1",
                client_id=client_id,
                label="Ferienhaus Tessin",
                position_type="Immobilien",
                assignment="Anderes Vermögen",
                current_value_rappen=1_000_000_00,
                currency="CHF",
                property_usage="Ferienimmobilie",
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            update_wealth_position(
                client_id=client_id,
                wp_id="property-risk-1",
                body=WealthPositionUpdate(asset_expected_return_bps=100_000),
                db=session,
                current_user=advisor_user,
            )
    assert exc_info.value.status_code == 422
    assert "Immobilien" in exc_info.value.detail

    with session_factory() as session:
        update_wealth_position(
            client_id=client_id,
            wp_id="property-risk-1",
            body=WealthPositionUpdate(asset_expected_return_bps=150),
            db=session,
            current_user=advisor_user,
        )
    with session_factory() as session:
        prop = session.query(WealthPosition).filter(WealthPosition.id == "property-risk-1").first()
        assert prop.asset_expected_return_bps == 150


def _seed_linked_property_and_mortgage(session_factory, client_id, advisor_user):
    with session_factory() as session:
        session.add(
            WealthPosition(
                id="property-1",
                client_id=client_id,
                label="Eigentumswohnung Zürich",
                position_type="Immobilien",
                assignment="Anderes Vermögen",
                current_value_rappen=120000000,
                currency="CHF",
                property_usage="Selbstgenutzt",
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

    with session_factory() as session:
        result = create_wealth_position(
            client_id=client_id,
            body=WealthPositionCreate(
                label="Hypothek Eigenheim",
                position_type="Hypothek",
                assignment="Verbindlichkeit",
                current_value_rappen=78000000,
                mortgage_bank="UBS",
                mortgage_type="Festhypothek",
                mortgage_linked_property_id="property-1",
            ),
            db=session,
            current_user=advisor_user,
        )
    return result.id


def test_delete_property_rejected_while_mortgage_still_linked_and_active(session_factory, advisor_user):
    """MORTGAGE-LINK-001: der Write-time-Guard (_validate_mortgage_link) allein
    verhindert keinen Orphan -- eine gueltig verknuepfte Immobilie durfte
    bisher trotz aktiver Hypothek soft-deleted werden."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)
    _seed_linked_property_and_mortgage(session_factory, client_id, advisor_user)

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            delete_wealth_position(
                client_id=client_id,
                wp_id="property-1",
                db=session,
                current_user=advisor_user,
            )
    assert exc_info.value.status_code == 422
    assert "verknüpfte Hypothek" in exc_info.value.detail

    # Property bleibt aktiv/undeleted -- kein Orphan-Link entstanden.
    with session_factory() as session:
        prop = session.query(WealthPosition).filter(WealthPosition.id == "property-1").first()
        assert prop.deleted_at is None
        assert prop.is_active == 1


def test_deactivate_property_rejected_while_mortgage_still_linked_and_active(session_factory, advisor_user):
    """Symmetrischer Guard fuer den Deactivate-Pfad (is_active=false via PUT),
    nicht nur fuer Soft-Delete."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)
    _seed_linked_property_and_mortgage(session_factory, client_id, advisor_user)

    with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            update_wealth_position(
                client_id=client_id,
                wp_id="property-1",
                body=WealthPositionUpdate(is_active=False),
                db=session,
                current_user=advisor_user,
            )
    assert exc_info.value.status_code == 422
    assert "verknüpfte Hypothek" in exc_info.value.detail


def test_delete_property_allowed_once_mortgage_deactivated_first(session_factory, advisor_user):
    """Nach Re-link/Deaktivierung der Hypothek ist der Delete-Pfad wieder frei
    -- der Guard blockiert nur, solange eine aktive Hypothek verknuepft ist."""
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)
    mortgage_id = _seed_linked_property_and_mortgage(session_factory, client_id, advisor_user)

    with session_factory() as session:
        update_wealth_position(
            client_id=client_id,
            wp_id=mortgage_id,
            body=WealthPositionUpdate(is_active=False),
            db=session,
            current_user=advisor_user,
        )

    with session_factory() as session:
        delete_wealth_position(
            client_id=client_id,
            wp_id="property-1",
            db=session,
            current_user=advisor_user,
        )

    with session_factory() as session:
        prop = session.query(WealthPosition).filter(WealthPosition.id == "property-1").first()
        assert prop.deleted_at is not None


def test_generate_target_allocation_reflects_cashflow_and_goal_constraints(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add_all(
            [
                WealthPosition(
                    id="depot-1",
                    client_id=client_id,
                    label="Depot Hauptbank",
                    position_type="Depot",
                    assignment="Beratungsvermögen",
                    current_value_rappen=60000000,
                    currency="CHF",
                    alloc_equities_bps=7000,
                    alloc_bonds_bps=1500,
                    alloc_real_estate_bps=0,
                    alloc_liquidity_bps=1000,
                    alloc_alternatives_bps=500,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                WealthPosition(
                    id="property-1",
                    client_id=client_id,
                    label="Renditeliegenschaft",
                    position_type="Immobilien",
                    assignment="Anderes Vermögen",
                    current_value_rappen=90000000,
                    currency="CHF",
                    property_usage="Vermietet",
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="income-1",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Einkommen",
                    amount_rappen=18000000,
                    currency="CHF",
                    frequency="jährlich",
                    nature="wiederkehrend",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="expense-1",
                    client_id=client_id,
                    cashflow_type="Expense",
                    label="Kosten",
                    amount_rappen=12000000,
                    currency="CHF",
                    frequency="jährlich",
                    nature="wiederkehrend",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Goal(
                    id="goal-1",
                    mandate_id=mandate_id,
                    client_id=client_id,
                    goal_family="Cashflow",
                    goal_type="Einmalige_Ausgabe",
                    label="Eigenmittel Kauf",
                    rank=1,
                    goal_scope="Beratungsvermögen",
                    value_mode="nominal",
                    target_amount_rappen=15000000,
                    horizon_years=2,
                    hardness="Hart",
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
            ]
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        result = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={
                "limits": {"minReserve": "120'000"},
                "assetClasses": {"liquidityReserveTarget": "150'000", "equitiesGeo": "Schweiz Fokus"},
                "tilts": {},
                "policy": {},
                "product": {},
                "geo": {},
            },
        )

    assert result["target_allocation"].mandate_id == mandate_id
    assert result["reserve_needed_rappen"] >= 15000000
    liquidity_bucket = next(bucket for bucket in result["buckets"] if bucket["asset_class"] == "Liquiditaet")
    # The SAA reserve is CHF-denominated on the original advisory base and
    # capped by the SAME ceiling the external carve-out used:
    # c = min(House liquidity max 200, 300) = 200 bps -> 2 % of 600k = 12k
    # internal, 138k external. The 12k are normalized on the smaller
    # investable base 462k: ceil(12'000 * 10'000 / 462'000) = 260 bps.
    # (RESERVE-CEILING-001: this oracle used to pin 390 bps = 3 % of A,
    # which reserved R + 1 % of A on top of the external carve-out.)
    persisted_constraints = json.loads(
        result["target_allocation"].effective_constraints_json
    )
    assert result["external_reserve_rappen"] == 138_000_00
    assert persisted_constraints["reserve_floor_bps"] == 260
    assert liquidity_bucket["target_weight_bps"] >= 260
    assert round(
        result["investable_advisory_wealth_rappen"]
        * liquidity_bucket["target_weight_bps"]
        / 10000
    ) >= 12_000_00
    assert result["external_reserve_rappen"] > 0
    assert any(
        "Liquiditaetsbedarf" in reason
        or "Liquiditaetsquote" in reason
        or "externe Reserve ausserhalb des Mandats empfohlen" in reason
        for reason in result["reasoning"]
    )


def test_generate_target_allocation_respects_manual_band_overrides(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-bands-1",
                client_id=client_id,
                label="Depot Bandbreiten",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=90000000,
                currency="CHF",
                alloc_equities_bps=6000,
                alloc_bonds_bps=2500,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.flush()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        result = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={
                "policy": {},
                "tilts": {},
                "product": {},
                "limits": {},
                "geo": {},
                "assetClasses": {},
                "bands": {
                    "equities": {"min_bps": 6000, "target_bps": 6500, "max_bps": 7200},
                    "bonds": {"min_bps": 1200, "target_bps": 1500, "max_bps": 2200},
                    "real_estate": {"min_bps": 400, "target_bps": 700, "max_bps": 1200},
                    "alternatives": {"min_bps": 300, "target_bps": 500, "max_bps": 800},
                    "liquidity": {"min_bps": 800, "target_bps": 800, "max_bps": 1200},
                },
            },
        )

    target = result["target_allocation"]
    # In stochastic mode the manual target is a starting preference; the
    # hard contract is the persisted band. The solver may choose any feasible
    # point inside it.
    assert 6000 <= int(target.target_equities_bps) <= 7200
    assert int(target.band_equities_min_bps) == 6000
    assert int(target.band_equities_max_bps) == 7200
    assert any("Bandbreiten" in reason for reason in result["reasoning"])


def test_generate_target_allocation_uses_weighted_risk_budget(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-risky-1",
                client_id=client_id,
                label="Depot Risikobudget",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=100000000,
                currency="CHF",
                alloc_equities_bps=7000,
                alloc_bonds_bps=1500,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.flush()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        result = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
        )

    assert result["risk_budget_bps"] == 10000
    assert result["risky_fraction_total_bps"] <= result["risk_budget_bps"]
    assert result["risky_fraction_total_bps"] < (
        int(result["target_allocation"].target_equities_bps)
        + int(result["target_allocation"].target_real_estate_bps)
        + int(result["target_allocation"].target_alternatives_bps)
    )
    equities_sub = [item for item in result["sub_allocations"] if item["asset_class"] == "Aktien"]
    assert equities_sub
    assert all(item["risky_fraction_bps"] is not None for item in equities_sub)


def test_current_payload_rebuild_uses_stored_allocation_preferences(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-pref-snapshot-1",
                client_id=client_id,
                label="Depot Preference Snapshot",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=100000000,
                currency="CHF",
                alloc_equities_bps=7000,
                alloc_bonds_bps=1500,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.flush()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        generated = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={
                "policy": {},
                "tilts": {},
                "product": {},
                "limits": {},
                "geo": {},
                "assetClasses": {
                    "equitiesGeo": "Schwellenländer",
                    "bondsHighYield": True,
                    "bondsEmerging": True,
                },
            },
        )
        allocation = generated["target_allocation"]
        policy, cma = ensure_runtime_reference_data(session, advisor_user.id)
        assessment = session.query(RiskAssessment).filter(
            RiskAssessment.mandate_id == mandate_id,
            RiskAssessment.is_current == 1,
        ).one()
        rebuilt = build_target_payload_from_allocation(
            db=session,
            mandate=mandate,
            allocation=allocation,
            policy=policy,
            cma=cma,
            assessment=assessment,
            preferences=None,
        )

    generated_em = next(
        item for item in generated["sub_allocations"]
        if item["sub_asset_class"] == "Aktien Schwellenlaender"
    )
    rebuilt_em = next(
        item for item in rebuilt["sub_allocations"]
        if item["sub_asset_class"] == "Aktien Schwellenlaender"
    )
    assert rebuilt_em["target_weight_bps"] == generated_em["target_weight_bps"]
    assert rebuilt_em["target_weight_bps"] >= 1000
    assert not any("Mandatspraeferenzen" in item for item in rebuilt["reasoning"])


def test_generate_target_allocation_uses_dated_cashflow_series(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-dated-1",
                client_id=client_id,
                label="Depot Hauptbank",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=50000000,
                currency="CHF",
                alloc_equities_bps=6000,
                alloc_bonds_bps=2500,
                alloc_real_estate_bps=0,
                alloc_liquidity_bps=1000,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add_all(
            [
                Cashflow(
                    id="income-dated-1",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="Lohn bis 2032",
                    amount_rappen=1200000,
                    currency="CHF",
                    frequency="monatlich",
                    nature="wiederkehrend",
                    valid_from="2026-01-01",
                    valid_until="2032-12-31",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="income-dated-2",
                    client_id=client_id,
                    cashflow_type="Income",
                    label="3a in 2028",
                    amount_rappen=35000000,
                    currency="CHF",
                    frequency="einmalig",
                    nature="einmalig",
                    valid_from="2028-06-30",
                    valid_until="2028-06-30",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Cashflow(
                    id="expense-dated-1",
                    client_id=client_id,
                    cashflow_type="Expense",
                    label="Lebenshaltung",
                    amount_rappen=500000,
                    currency="CHF",
                    frequency="monatlich",
                    nature="wiederkehrend",
                    is_inflation_linked=0,
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Goal(
                    id="goal-dated-1",
                    mandate_id=mandate_id,
                    client_id=client_id,
                    goal_family="Vermoegen",
                    goal_type="Vermögensziel",
                    label="Familienvermögen",
                    rank=1,
                    goal_scope="Beratungsvermögen",
                    value_mode="nominal",
                    target_wealth_rappen=180000000,
                    horizon_years=9,
                    hardness="Hart",
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
            ]
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        # Die Cashflow-Serie beginnt beim Kalenderjahr des Bewertungsstichtags;
        # die Fixture-Daten sind fest auf 2026 datiert (3a-Bezug 2028 = Index 2).
        # Der Lauf bindet sonst die Wanduhr -> nur im Kalenderjahr 2026 gruen.
        with bound_valuation_date(_CASHFLOW_FIXTURE_AS_OF):
            result = generate_target_allocation(
                db=session,
                mandate=mandate,
                user_id=advisor_user.id,
                preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            )

    assert result["annual_net_cashflow_rappen"] == 8400000
    # K-03: erstes Jahr ab Stichtag 27.03.: Lohn 01.04.-01.12. = 9 x 12'000,
    # Lebenshaltung ohne Datum ab 27.03. = 10 x 5'000 -> 58'000 (Jahressumme bleibt 84'000).
    assert result["cashflow_projection_series_rappen"][:4] == [5800000, 8400000, 43400000, 8400000]
    assert result["cashflow_projection_series_rappen"][7] == -6000000
    assert len(result["cashflow_projection_series_rappen"]) >= 9


def test_h285_01_undated_cashflows_project_the_same_for_every_frequency(session_factory, advisor_user):
    """H285-01: Depot 500'000, Lohn 120'000, Ausgaben 60'000, keine Daten,
    Stichtag 14.12.2026. Jaehrlich und monatlich erfasst muessen Zahlungsstrom,
    Reserve und SOLL-Reihe gleich sein (vorher Jahr 0: +60'000 gegen +5'000).
    Mit Hypothek 800'000 zu 1.6 % zaehlt der Zins im Stichtagsjahr 1/12."""
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    stamp = "2026-12-14T00:00:00.000Z"
    prefs = {"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}}

    def _run(session):
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        with bound_valuation_date(date(2026, 12, 14)):
            return generate_target_allocation(db=session, mandate=mandate, user_id=advisor_user.id, preferences=prefs)

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(), mandate_id=mandate_id, db=session, current_user=advisor_user,
            body=RiskAssessmentCreate(
                q_income_points=4, q_obligations_points=4, q_savings_points=12, q_wealth_points=12,
                investment_horizon_label="Mehr als 12 Jahre", investment_horizon_years=15,
                q_investment_goal_points=4, q_risk_preference_points=4, q_risk_behavior_points=4,
                answers=complete_risk_questionnaire_answers(),
            ),
        )
        session.add(WealthPosition(
            id="depot-h285", client_id=client_id, label="Depot", position_type="Depot",
            assignment="Beratungsvermögen", current_value_rappen=50000000, currency="CHF",
            alloc_equities_bps=5000, alloc_bonds_bps=4000, alloc_real_estate_bps=0,
            alloc_liquidity_bps=1000, alloc_alternatives_bps=0, is_active=1, created_at=stamp, updated_at=stamp,
        ))
        for cf_id, cf_type, annual in (("h285-lohn", "Income", 12000000), ("h285-leben", "Expense", 6000000)):
            session.add(Cashflow(
                id=cf_id, client_id=client_id, cashflow_type=cf_type, label=cf_id, amount_rappen=annual,
                currency="CHF", frequency="jährlich", nature="wiederkehrend", is_inflation_linked=0,
                is_active=1, created_at=stamp, updated_at=stamp,
            ))
        session.commit()
        yearly = _run(session)

    with session_factory() as session:
        for row in session.query(Cashflow).filter(Cashflow.client_id == client_id).all():
            row.frequency = "monatlich"
            row.amount_rappen = row.amount_rappen // 12
        session.commit()
        monthly = _run(session)

    # 60'000 x 1/12 = 5'000 im Stichtagsjahr, danach 60'000 -- fuer beide Frequenzen.
    assert yearly["cashflow_projection_series_rappen"][:3] == [500000, 6000000, 6000000]
    assert monthly["cashflow_projection_series_rappen"] == yearly["cashflow_projection_series_rappen"]
    assert monthly["reserve_needed_rappen"] == yearly["reserve_needed_rappen"]
    assert monthly["strategy_base_rappen"] == yearly["strategy_base_rappen"]
    assert monthly["simulation"]["target_mix_series_rappen"] == yearly["simulation"]["target_mix_series_rappen"]

    with session_factory() as session:
        session.add(WealthPosition(
            id="haus-h285", client_id=client_id, label="Eigenheim", position_type="Immobilien",
            assignment="Anderes Vermögen", current_value_rappen=100000000, currency="CHF",
            property_usage="Selbstgenutzt", is_active=1, created_at=stamp, updated_at=stamp,
        ))
        session.add(WealthPosition(
            id="hypo-h285", client_id=client_id, label="Hypothek", position_type="Hypothek",
            assignment="Verbindlichkeit", current_value_rappen=80000000, currency="CHF",
            mortgage_type="Festhypothek", mortgage_interest_rate_bps=160,
            mortgage_linked_property_id="haus-h285", is_active=1, created_at=stamp, updated_at=stamp,
        ))
        session.commit()
        with_mortgage = _run(session)

    # Zins 12'800 x 1/12 = 1'066.67 -> 5'000 - 1'066.67 = 3'933.33 (vorher -7'800
    # und Reserve 7'800); Folgejahr 60'000 - 12'800 = 47'200.
    assert with_mortgage["cashflow_projection_series_rappen"][:2] == [393333, 4720000]
    assert with_mortgage["reserve_needed_rappen"] == yearly["reserve_needed_rappen"]


def test_generate_target_allocation_exposes_simulation_and_asset_assumptions(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-sim-1",
                client_id=client_id,
                label="Depot Simulation",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=100000000,
                currency="CHF",
                alloc_equities_bps=5500,
                alloc_bonds_bps=3000,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add(
            Cashflow(
                id="cf-sim-1",
                client_id=client_id,
                cashflow_type="Income",
                label="Sparquote",
                amount_rappen=1200000,
                currency="CHF",
                frequency="monatlich",
                nature="wiederkehrend",
                valid_from="2026-01-01",
                valid_until="2035-12-31",
                is_inflation_linked=0,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        result = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={
                "policy": {},
                "tilts": {},
                "product": {},
                "limits": {},
                "geo": {},
                "assetClasses": {},
                "simulation": {"horizonYears": 12, "stressMultiplier": 1.5, "rebalanceMode": "bands", "monteCarloRuns": 900},
            },
        )

    simulation = result["simulation"]
    monte_carlo = result["monte_carlo"]
    assumptions = {item["asset_class"]: item for item in result["asset_class_assumptions"]}
    # SIM-HORIZON-FROM-RISK-PROFILE-001: der Praeferenzwert 12 wird ignoriert;
    # der Anlagehorizont des Risikoprofils ("Mehr als 12 Jahre" = 15) bestimmt.
    assert simulation["horizon_years"] == 15
    assert simulation["start_year"] == date.today().year
    assert len(simulation["year_labels"]) == 16
    assert len(simulation["target_mix_series_rappen"]) == 16
    assert len(simulation["current_mix_series_rappen"]) == 16
    assert len(simulation["real_target_series_rappen"]) == 16
    assert simulation["stress_multiplier"] == 1.5
    assert simulation["rebalance_mode"] == "bands"
    assert monte_carlo["simulations"] == 900
    assert monte_carlo["horizon_years"] == 15
    assert len(monte_carlo["year_labels"]) == 16
    assert len(monte_carlo["target_p50_series_rappen"]) == 16
    assert len(monte_carlo["target_p10_series_rappen"]) == 16
    assert len(monte_carlo["goal_summaries"]) == 0
    assert monte_carlo["target_p90_series_rappen"][-1] >= monte_carlo["target_p50_series_rappen"][-1] >= monte_carlo["target_p10_series_rappen"][-1]
    assert monte_carlo["target_var_95_1y_bps"] <= monte_carlo["target_cvar_95_1y_bps"] <= 10000
    assert 0 <= monte_carlo["target_loss_probability_1y_pct"] <= 100
    assert 0 <= monte_carlo["target_max_drawdown_p50_bps"] <= monte_carlo["target_max_drawdown_p95_bps"] <= 10000
    assert 0 <= monte_carlo["target_downside_probability_pct"] <= 100
    assert assumptions["Aktien"]["risky_fraction_bps"] >= assumptions["Obligationen"]["risky_fraction_bps"]
    assert assumptions["Aktien"]["expected_return_bps"] > assumptions["Obligationen"]["expected_return_bps"]
    assert assumptions["Liquiditaet"]["market_data_role"].startswith("Live-Preise")
    assert any("Pfadsimulation" in item for item in result["reasoning"])
    # DECUM-DEPLETION-001: die vier Verzehr-/Depletion-Felder (#96) MUSSEN den
    # Pydantic-Response-Schema-Roundtrip ueberleben -- vorher verwarf pydantic
    # v2 (extra="ignore" default, Felder waren nie deklariert) sie lautlos, und
    # das Frontend las "undefined" als 0% Verzehr-Risiko (Falsch-Negativ).
    for key in (
        "target_depletion_probability_pct",
        "target_depletion_median_year",
        "current_depletion_probability_pct",
        "current_depletion_median_year",
    ):
        assert key in result["monte_carlo"]
    validated = TargetAllocationGenerateResponse.model_validate(result)
    assert validated.monte_carlo.simulations == 900
    assert validated.monte_carlo.target_depletion_probability_pct == result["monte_carlo"]["target_depletion_probability_pct"]
    assert validated.monte_carlo.current_depletion_probability_pct == result["monte_carlo"]["current_depletion_probability_pct"]
    assert validated.monte_carlo.target_depletion_median_year == result["monte_carlo"]["target_depletion_median_year"]
    assert validated.monte_carlo.current_depletion_median_year == result["monte_carlo"]["current_depletion_median_year"]
    # Reine Akkumulation in dieser Fixture -> kein Verzehr, aber die Felder muessen
    # trotzdem als echte 0 / None ankommen (nicht als fehlend).
    assert validated.monte_carlo.target_depletion_probability_pct == 0
    assert validated.monte_carlo.target_depletion_median_year is None
    # model_dump() muss die Felder ebenfalls ausgeben (API-Response-Serialisierung).
    dumped = validated.monte_carlo.model_dump()
    assert dumped["target_depletion_probability_pct"] == 0
    assert dumped["target_depletion_median_year"] is None


def test_generate_target_allocation_goal_analysis_exposes_timing_and_return_targets(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-goal-analysis-1",
                client_id=client_id,
                label="Depot Analyse",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=60000000,
                currency="CHF",
                alloc_equities_bps=6000,
                alloc_bonds_bps=2500,
                alloc_real_estate_bps=0,
                alloc_liquidity_bps=1000,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add_all(
            [
                Goal(
                    id="goal-timing-oneoff",
                    mandate_id=mandate_id,
                    client_id=client_id,
                    goal_family="Cashflow",
                    goal_type="Einmalige_Ausgabe",
                    label="Eigenmittel",
                    rank=1,
                    goal_scope="Beratungsvermögen",
                    value_mode="nominal",
                    target_amount_rappen=35000000,
                    start_date="2028-06-30",
                    target_date="2028-06-30",
                    hardness="Hart",
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Goal(
                    id="goal-timing-recurring",
                    mandate_id=mandate_id,
                    client_id=client_id,
                    goal_family="Cashflow",
                    goal_type="Pensionsausgabe",
                    label="Pensionsbedarf",
                    rank=2,
                    goal_scope="Beratungsvermögen",
                    value_mode="nominal",
                    target_amount_rappen=800000,
                    start_date="2032-01-01",
                    target_date="2040-12-31",
                    frequency="monatlich",
                    hardness="Primär",
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
                Goal(
                    id="goal-timing-return",
                    mandate_id=mandate_id,
                    client_id=client_id,
                    goal_family="Rendite",
                    goal_type="Renditeziel",
                    label="Renditeziel",
                    rank=3,
                    goal_scope="Gesamtvermögen",
                    value_mode="nominal",
                    target_return_bps=450,
                    target_date="2034-12-31",
                    hardness="Opportunistisch",
                    is_active=1,
                    created_at="2026-03-27T00:00:00.000Z",
                    updated_at="2026-03-27T00:00:00.000Z",
                ),
            ]
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        # Ziel "Eigenmittel" faellt fest am 2028-06-30 an; ab 2028-07-01 waere
        # es gegen die Wanduhr ueberfaellig und die Ziel-Lifecycle-Pruefung
        # blockierte den Lauf. Stichtag deshalb fest wie bei den anderen auf
        # 2026 datierten Fixtures.
        with bound_valuation_date(_CASHFLOW_FIXTURE_AS_OF):
            result = generate_target_allocation(
                db=session,
                mandate=mandate,
                user_id=advisor_user.id,
                preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            )

    analysis = {item["label"]: item for item in result["goal_analysis"]}
    assert analysis["Eigenmittel"]["timing_label"] == "am 2028-06-30"
    assert analysis["Eigenmittel"]["frequency"] is None
    assert analysis["Eigenmittel"]["path_success_rate_pct"] is not None
    assert analysis["Pensionsbedarf"]["timing_label"].endswith("bis 2040-12-31")
    assert analysis["Pensionsbedarf"]["projected_value_p90_rappen"] >= analysis["Pensionsbedarf"]["projected_value_p50_rappen"] >= analysis["Pensionsbedarf"]["projected_value_p10_rappen"]
    assert analysis["Renditeziel"]["target_return_bps"] == 450
    assert analysis["Renditeziel"]["target_wealth_rappen"] is None
    assert analysis["Renditeziel"]["timing_label"] == "bis 2034-12-31"
    assert analysis["Renditeziel"]["funded_ratio_p50"] is not None


def test_inflate_real_goal_target_rappen_compounds_inflation():
    expected = int(round(50_000_000 * ((1 + 150 / 10000) ** 10)))
    assert _inflate_real_goal_target_rappen(50_000_000, 10, [150] * 10) == expected


def test_goal_weight_respects_hardness_multiplier():
    primary = Goal(rank=2, hardness="Primär")
    hard = Goal(rank=2, hardness="Hart")
    opportunistic = Goal(rank=2, hardness="Opportunistisch")

    assert _goal_weight(hard) == _goal_weight(primary) * 2
    assert _goal_weight(opportunistic) < _goal_weight(primary)


def test_growth_goals_for_equity_tilt_respects_hard_protection_goals():
    goals = [
        Goal(goal_type="Kapitalerhalt", hardness="Hart"),
        Goal(goal_type="Renditeziel", hardness="Opportunistisch"),
        Goal(goal_type="Vermoegensziel", hardness="Primär"),
    ]

    eligible = _growth_goals_for_equity_tilt(goals)

    assert [goal.goal_type for goal in eligible] == ["Vermoegensziel"]


def test_generate_target_allocation_clamps_monte_carlo_runs(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-clamp-runs",
                client_id=client_id,
                label="Depot Clamp",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=50000000,
                currency="CHF",
                alloc_equities_bps=5000,
                alloc_bonds_bps=3500,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        low_runs = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"simulation": {"monteCarloRuns": 50}},
        )
        high_runs = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"simulation": {"monteCarloRuns": 90000}},
        )

    assert low_runs["monte_carlo"]["simulations"] == 250
    # H-375 F1 (CIO-Entscheid): Obergrenze 20'000 antithetische Pfade (vorher 2500).
    assert high_runs["monte_carlo"]["simulations"] == 20_000


def test_build_target_payload_from_allocation_exposes_monte_carlo(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-build-target-1",
                client_id=client_id,
                label="Depot Payload",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=80000000,
                currency="CHF",
                alloc_equities_bps=5000,
                alloc_bonds_bps=3500,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add(
            Goal(
                id="goal-build-target-wealth",
                mandate_id=mandate_id,
                client_id=client_id,
                goal_family="Vermoegen",
                goal_type="Vermoegensziel",
                label="Kapitalausbau",
                rank=1,
                goal_scope="Beratungsvermögen",
                value_mode="nominal",
                target_wealth_rappen=120000000,
                target_date="2035-12-31",
                hardness="Primär",
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        generated = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"simulation": {"horizonYears": 10, "stressMultiplier": 1.0, "rebalanceMode": "calendar", "monteCarloRuns": 600}},
        )
        allocation = generated["target_allocation"]
        policy, cma = ensure_runtime_reference_data(session, advisor_user.id)
        assessment = session.query(RiskAssessment).filter(RiskAssessment.mandate_id == mandate_id, RiskAssessment.is_current == 1).one()
        payload_result = build_target_payload_from_allocation(
            db=session,
            mandate=mandate,
            allocation=allocation,
            policy=policy,
            cma=cma,
            assessment=assessment,
            preferences={"simulation": {"horizonYears": 10, "stressMultiplier": 1.0, "rebalanceMode": "calendar", "monteCarloRuns": 600}},
        )

    assert payload_result["monte_carlo"]["simulations"] == 600
    # SIM-HORIZON-FROM-RISK-PROFILE-001: Praeferenzwert 10 ignoriert, Risikoprofil = 15.
    assert payload_result["monte_carlo"]["horizon_years"] == 15
    assert payload_result["monte_carlo"]["year_labels"][0] == date.today().year
    assert payload_result["goal_analysis"][0]["path_success_rate_pct"] is not None
    assert any("Pfadsimulation" in item for item in payload_result["reasoning"])


def test_generate_recommendation_run_builds_product_positions(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    reference_day = date.fromordinal(date.today().toordinal() - 1)
    payload_result = None

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-1",
                client_id=client_id,
                label="Depot Hauptbank",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=80000000,
                currency="CHF",
                alloc_equities_bps=6500,
                alloc_bonds_bps=2000,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        allocation = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={
                "policy": {"homeBias": "ch_focus"},
                "tilts": {"defense": "overweight", "gaming": "underweight"},
                "product": {"fundsOnly": True},
                "limits": {},
                "geo": {},
                "assetClasses": {"equitiesGeo": "Global", "altsGold": True, "liquidityInstrument": "Festgeld"},
            },
        )
        session.commit()
        result = generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={
                "policy": {"homeBias": "ch_focus"},
                "tilts": {"defense": "overweight", "gaming": "underweight"},
                "product": {"fundsOnly": True},
                "limits": {},
                "geo": {},
                "assetClasses": {"equitiesGeo": "Global", "altsGold": True, "liquidityInstrument": "Festgeld"},
            },
            target_allocation_id=allocation["target_allocation"].id,
            depot_bank="Testbank Fiktiv",
        )
        hydrated = build_recommendation_payload_from_run(
            db=session,
            mandate=mandate,
            run=result["run"],
            user_id=advisor_user.id,
            preferences=None,
        )
        if hydrated["positions"]:
            session.add(
                PriceHistory(
                    id="price-hydrated-1-ref",
                    product_id=hydrated["positions"][0]["product_id"],
                    price_date=reference_day.isoformat(),
                    price_rappen=100000,
                    currency="CHF",
                    source="yfinance",
                    fetched_at=reference_day.isoformat() + "T18:00:00.000Z",
                )
            )
            session.add(
                PriceHistory(
                    id="price-hydrated-1-live",
                    product_id=hydrated["positions"][0]["product_id"],
                    price_date=date.today().isoformat(),
                    price_rappen=123450,
                    currency="CHF",
                    source="yfinance",
                    fetched_at=date.today().isoformat() + "T18:00:00.000Z",
                )
            )
            session.commit()
            hydrated = build_recommendation_payload_from_run(
                db=session,
                mandate=mandate,
                run=result["run"],
                user_id=advisor_user.id,
                preferences=None,
            )
            policy, cma = ensure_runtime_reference_data(session, advisor_user.id)
            assessment = session.query(RiskAssessment).filter(
                RiskAssessment.mandate_id == mandate_id,
                RiskAssessment.is_current == 1,
            ).one()
            payload_result = build_target_payload_from_allocation(
                db=session,
                mandate=mandate,
                allocation=allocation["target_allocation"],
                policy=policy,
                cma=cma,
                assessment=assessment,
                preferences=None,
            )

    assert result["run"].mandate_id == mandate_id
    assert result["positions"]
    assert result["average_ter_bps"] >= 0
    assert len({position["product_id"] for position in result["positions"]}) == len(result["positions"])
    assert any("Umsetzung ueber Testbank Fiktiv" in position["rationale"] for position in result["positions"])
    assert hydrated["run"].id == result["run"].id
    assert len(hydrated["positions"]) == len(result["positions"])
    assert hydrated["target_allocation_id"] == allocation["target_allocation"].id
    assert "market_data_quality" in hydrated
    assert hydrated["market_data_quality"]["active_products_count"] == len(hydrated["positions"])
    assert hydrated["market_data_quality"]["mapping_gap_count"] == 0
    assert any(position["latest_price_date"] == date.today().isoformat() for position in hydrated["positions"])
    assert hydrated["live_rebalancing"] is not None
    assert hydrated["live_rebalancing"]["position_drifts"]
    assert any(position["lookup_mode"] in {"direct", "proxy", "synthetic_par"} for position in hydrated["positions"])
    assert any(position["lookup_symbol"] for position in hydrated["positions"])
    assert any(
        position["reference_price_date"] in {reference_day.isoformat(), date.today().isoformat()}
        for position in hydrated["positions"]
    )
    assert any(position["current_market_value_rappen"] not in (None, position["target_amount_rappen"]) for position in hydrated["positions"])
    assert payload_result is not None
    assert payload_result["live_rebalancing"] is not None
    assert payload_result["live_rebalancing"]["bucket_drifts"]


def test_recommendation_payload_prefers_actual_holdings_for_live_drift(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    reference_day = date.fromordinal(date.today().toordinal() - 1)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-holdings-1",
                client_id=client_id,
                label="Depot Holdings",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=80000000,
                currency="CHF",
                alloc_equities_bps=6500,
                alloc_bonds_bps=2000,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        allocation = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
        )
        result = generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            target_allocation_id=allocation["target_allocation"].id,
            depot_bank="Testbank Fiktiv",
        )
        assert result["positions"]
        first_position = result["positions"][0]
        session.add(
            PriceHistory(
                id="price-holding-ref",
                product_id=first_position["product_id"],
                price_date=reference_day.isoformat(),
                price_rappen=100000,
                currency="CHF",
                source="yfinance",
                fetched_at=reference_day.isoformat() + "T18:00:00.000Z",
            )
        )
        session.add(
            PriceHistory(
                id="price-holding-live",
                product_id=first_position["product_id"],
                price_date=date.today().isoformat(),
                price_rappen=125000,
                currency="CHF",
                source="yfinance",
                fetched_at=date.today().isoformat() + "T18:00:00.000Z",
            )
        )
        session.flush()
        session.add(
            RecommendationHolding(
                id="holding-1",
                run_id=result["run"].id,
                recommendation_position_id=first_position["id"],
                product_id=first_position["product_id"],
                depot_bank="Testbank Fiktiv",
                custody_account_number="CH-DEPOT-1",
                as_of_date=date.today().isoformat(),
                units_milli=1500,
                avg_cost_price_rappen=101000,
                source="manual",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        hydrated = build_recommendation_payload_from_run(
            db=session,
            mandate=mandate,
            run=result["run"],
            user_id=advisor_user.id,
            preferences=None,
        )

    first_hydrated = next(item for item in hydrated["positions"] if item["id"] == first_position["id"])
    assert hydrated["live_rebalancing"] is not None
    assert hydrated["live_rebalancing"]["holding_positions_count"] == 1
    assert hydrated["live_rebalancing"]["implied_positions_count"] >= 0
    assert first_hydrated["holding_present"] is True
    assert first_hydrated["valuation_basis"] == "actual_holding_units"
    assert first_hydrated["holding_depot_bank"] == "Testbank Fiktiv"
    assert first_hydrated["holding_units_milli"] == 1500
    assert first_hydrated["current_units_milli"] == 1500
    assert first_hydrated["current_market_value_rappen"] == 187500
    assert hydrated["warnings"] == [] or all(isinstance(item, str) for item in hydrated["warnings"])


def test_recommendation_payload_marks_implied_units_from_holding_market_value(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    reference_day = date.fromordinal(date.today().toordinal() - 1)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-holdings-tiny-1",
                client_id=client_id,
                label="Depot Tiny Holding",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=80000000,
                currency="CHF",
                alloc_equities_bps=6500,
                alloc_bonds_bps=2000,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        allocation = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
        )
        result = generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            target_allocation_id=allocation["target_allocation"].id,
            depot_bank="Testbank Fiktiv",
        )
        first_position = result["positions"][0]
        session.add(
            PriceHistory(
                id="price-holding-tiny-ref",
                product_id=first_position["product_id"],
                price_date=reference_day.isoformat(),
                price_rappen=100000,
                currency="CHF",
                source="yfinance",
                fetched_at=reference_day.isoformat() + "T18:00:00.000Z",
            )
        )
        session.flush()
        session.add(
            RecommendationHolding(
                id="holding-tiny-1",
                run_id=result["run"].id,
                recommendation_position_id=first_position["id"],
                product_id=first_position["product_id"],
                depot_bank="Testbank Fiktiv",
                custody_account_number="CH-DEPOT-TINY-1",
                as_of_date=date.today().isoformat(),
                market_value_rappen=1,
                source="manual",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        hydrated = build_recommendation_payload_from_run(
            db=session,
            mandate=mandate,
            run=result["run"],
            user_id=advisor_user.id,
            preferences=None,
        )

    first_hydrated = next(item for item in hydrated["positions"] if item["id"] == first_position["id"])
    assert first_hydrated["holding_present"] is True
    assert first_hydrated["holding_units_milli"] is None
    assert first_hydrated["valuation_basis"] == "implied_from_holding_market_value"
    assert first_hydrated["current_units_milli"] == first_hydrated["implied_units_milli"]


def test_upsert_position_holding_partial_update_preserves_existing_fields(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        policy, _ = ensure_runtime_reference_data(session, advisor_user.id)
        product = Product(
            id="product-holding-update-1",
            product_name="Swiss Equity ETF",
            provider="UBS",
            product_type="ETF",
            asset_class="Aktien",
            sub_asset_class="Aktien Schweiz Large Cap",
            currency="CHF",
            is_active=1,
            created_at="2026-03-27T00:00:00.000Z",
            updated_at="2026-03-27T00:00:00.000Z",
        )
        run = RecommendationRun(
            id="run-holding-update-1",
            mandate_id=mandate_id,
            client_id=client_id,
            policy_id=policy.id,
            run_type="initial",
            result_status="Draft",
            created_by=advisor_user.id,
            created_at="2026-03-27T00:00:00.000Z",
            updated_at="2026-03-27T00:00:00.000Z",
        )
        position = RecommendationPosition(
            id="position-holding-update-1",
            run_id=run.id,
            product_id=product.id,
            target_weight_bps=10000,
            target_amount_rappen=500000,
            rationale="Testposition",
            created_at="2026-03-27T00:00:00.000Z",
            updated_at="2026-03-27T00:00:00.000Z",
        )
        holding = RecommendationHolding(
            id="holding-update-1",
            run_id=run.id,
            recommendation_position_id=position.id,
            product_id=product.id,
            depot_bank="Testbank Fiktiv",
            custody_account_number="DEPOT-123",
            as_of_date="2026-03-27",
            units_milli=1000,
            market_value_rappen=125000,
            avg_cost_price_rappen=120000,
            source="manual",
            notes="Bestehende Notiz",
            created_at="2026-03-27T00:00:00.000Z",
            updated_at="2026-03-27T00:00:00.000Z",
        )
        session.add_all([product, run, position, holding])
        session.commit()

        result = upsert_position_holding(
            mandate_id=mandate_id,
            run_id=run.id,
            position_id=position.id,
            body=RecommendationHoldingUpsert(units_milli=1500),
            db=session,
            current_user=advisor_user,
        )

    assert result.units_milli == 1500
    assert result.market_value_rappen == 125000
    assert result.avg_cost_price_rappen == 120000
    assert result.depot_bank == "Testbank Fiktiv"
    assert result.custody_account_number == "DEPOT-123"
    assert result.as_of_date == "2026-03-27"
    assert result.notes == "Bestehende Notiz"


def test_generate_recommendation_run_carries_holdings_forward_by_product(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-carry-1",
                client_id=client_id,
                label="Depot Carry",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=80000000,
                currency="CHF",
                alloc_equities_bps=6500,
                alloc_bonds_bps=2000,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        allocation = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
        )
        first_run = generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            target_allocation_id=allocation["target_allocation"].id,
        )
        first_position = first_run["positions"][0]
        session.add(
            RecommendationHolding(
                id="holding-carry-1",
                run_id=first_run["run"].id,
                recommendation_position_id=first_position["id"],
                product_id=first_position["product_id"],
                depot_bank="Testbank Fiktiv",
                custody_account_number="CARRY-1",
                as_of_date=date.today().isoformat(),
                units_milli=7777,
                avg_cost_price_rappen=99000,
                source="manual",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        second_run = generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            target_allocation_id=allocation["target_allocation"].id,
        )
        hydrated = build_recommendation_payload_from_run(
            db=session,
            mandate=mandate,
            run=second_run["run"],
            user_id=advisor_user.id,
            preferences=None,
        )

    assert hydrated["run"].id == second_run["run"].id
    assert hydrated["live_rebalancing"]["holding_positions_count"] >= 1
    assert any(item["holding_present"] for item in hydrated["positions"])
    carried = next(item for item in hydrated["positions"] if item["holding_present"])
    assert carried["holding_units_milli"] == 7777
    assert carried["holding_depot_bank"] == "Testbank Fiktiv"
    assert carried["valuation_basis"] == "actual_holding_units"


def test_deleted_holding_does_not_resurface_from_older_runs(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-delete-carry-1",
                client_id=client_id,
                label="Depot Delete Carry",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=80000000,
                currency="CHF",
                alloc_equities_bps=6500,
                alloc_bonds_bps=2000,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        allocation = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
        )
        first_run = generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            target_allocation_id=allocation["target_allocation"].id,
        )
        first_position = first_run["positions"][0]
        session.add(
            RecommendationHolding(
                id="holding-delete-carry-1",
                run_id=first_run["run"].id,
                recommendation_position_id=first_position["id"],
                product_id=first_position["product_id"],
                depot_bank="Testbank Fiktiv",
                custody_account_number="DEL-1",
                as_of_date=date.today().isoformat(),
                units_milli=5000,
                avg_cost_price_rappen=99500,
                source="manual",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        second_run = generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            target_allocation_id=allocation["target_allocation"].id,
        )
        second_position = second_run["positions"][0]
        carried = session.query(RecommendationHolding).filter(
            RecommendationHolding.run_id == second_run["run"].id,
            RecommendationHolding.recommendation_position_id == second_position["id"],
            RecommendationHolding.deleted_at.is_(None),
        ).first()
        assert carried is not None
        carried.deleted_at = "2026-03-28T10:00:00.000Z"
        carried.updated_at = carried.deleted_at
        session.commit()

        third_run = generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
            target_allocation_id=allocation["target_allocation"].id,
        )
        hydrated = build_recommendation_payload_from_run(
            db=session,
            mandate=mandate,
            run=third_run["run"],
            user_id=advisor_user.id,
            preferences=None,
        )

    if hydrated["live_rebalancing"] is not None:
        assert hydrated["live_rebalancing"]["holding_positions_count"] == 0
    assert all(not item["holding_present"] for item in hydrated["positions"])


def test_review_engine_emits_market_data_trigger_for_missing_prices(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-market-trigger",
                client_id=client_id,
                label="Depot Trigger",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=90000000,
                currency="CHF",
                alloc_equities_bps=6000,
                alloc_bonds_bps=2500,
                alloc_real_estate_bps=500,
                alloc_liquidity_bps=500,
                alloc_alternatives_bps=500,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        allocation = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences=None,
        )
        session.commit()
        generate_recommendation_run(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences=None,
            target_allocation_id=allocation["target_allocation"].id,
            depot_bank="Testbank Fiktiv",
        )
        triggers = refresh_system_review_triggers(session, mandate, advisor_user.id)

    market_trigger = next((trigger for trigger in triggers if trigger.trigger_name == SYSTEM_TRIGGER_MARKET_DATA), None)
    assert market_trigger is not None
    assert market_trigger.status == "Ausgelöst"
    assert "ohne Preis" in str(market_trigger.triggered_value or "")


def _valid_finma_advisory_payload(**overrides) -> dict:
    """U-FINMA-2.1: AdvisoryLogCreate verlangt jetzt FIDLEG-Pflichtfelder."""
    base = dict(
        entry_type="Sonstiges",
        title="Smoke Log",
        description="Runtime contract test mit ausreichender Laenge fuer Validation.",
        entry_datetime="2026-03-27T14:00:00.000Z",
        duration_minutes=45,
        communication_channel="persoenlich",
        language="de",
        topics=["Sonstiges"],
        risk_warnings_given=[],
        cost_disclosure_given=False,
    )
    base.update(overrides)
    return base


def test_advisory_log_rejects_non_schema_decision_values():
    with pytest.raises(ValidationError):
        AdvisoryLogCreate(**_valid_finma_advisory_payload(decision="Umschichtung"))


def test_advisory_log_rejects_malformed_entry_datetime():
    """ADV-WORKFLOW-003 (Codex-Audit): entry_datetime hatte KEINE Format-
    Validierung -- ein syntaktisch unmoegliches Datum wie "9999-99-99" wurde
    bislang klaglos akzeptiert."""
    with pytest.raises(ValidationError):
        AdvisoryLogCreate(**_valid_finma_advisory_payload(entry_datetime="9999-99-99"))


def test_advisory_log_rejects_empty_entry_datetime():
    with pytest.raises(ValidationError):
        AdvisoryLogCreate(**_valid_finma_advisory_payload(entry_datetime=""))


def test_advisory_log_accepts_well_formed_entry_datetime_variants():
    """Regression: bestehende, wohlgeformte Varianten (mit/ohne Millisekunden,
    mit/ohne Z-Suffix) muessen weiterhin akzeptiert werden."""
    for value in (
        "2026-03-27T14:00:00.000Z",
        "2026-03-27T14:00:00Z",
        "2026-03-27T14:00:00",
        "2026-03-27",
    ):
        AdvisoryLogCreate(**_valid_finma_advisory_payload(entry_datetime=value))


def test_advisory_log_accepts_schema_allowed_decision_value(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = AdvisoryLogCreate(
        **_valid_finma_advisory_payload(
            decision="Strategie angepasst",
            entry_date="2026-03-27",
        )
    )

    with session_factory() as session:
        result = create_advisory_log_entry(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )

    # U-FINMA-2.1: Endpoint returnt jetzt ein dict via serialize_response
    if isinstance(result, dict):
        assert result["mandate_id"] == mandate_id
        assert result["decision"] == "Strategie angepasst"
        assert result["integrity_hash"] is not None
        assert result["version"] == 1
    else:
        assert result.mandate_id == mandate_id
        assert result.decision == "Strategie angepasst"


def _obsolete_create_trigger_normalizes_review_frequency_aliases(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        result = create_trigger(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=ReviewTriggerCreate(
                trigger_type="Zeit",
                trigger_name="Jahres-Review Alias",
                frequency="12 Monate",
                next_due_at="2027-03-27",
            ),
            db=session,
            current_user=advisor_user,
        )

    assert result.frequency == "jährlich"


def test_create_trigger_normalizes_review_frequency_aliases_v2(session_factory, advisor_user):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        result = create_trigger(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=ReviewTriggerCreate(
                trigger_type="Zeit",
                trigger_name="Jahres-Review Alias",
                frequency="12 Monate",
                next_due_at="2027-03-27",
            ),
            db=session,
            current_user=advisor_user,
        )

    assert result.frequency == "jährlich"


from signable_document_fixture import attach_archived_pdf  # noqa: E402


class _FakeSignRequest:
    """Minimaler Request-Stub fuer direkte sign_document()-Aufrufe in Tests
    (analog zu tests/test_auth05_bootstrap_admin_rate_limit.py::_FakeRequest) --
    _extract_client_ip() braucht nur .headers.get(...) und .client.host."""
    def __init__(self, host="127.0.0.1"):
        self.headers = {}
        self.client = type("C", (), {"host": host})()


_ADVISOR_SIGNATURE_PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
_CLIENT_SIGNATURE_PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def _satisfy_onboarding(session, mandate_id):
    from client_onboarding_fixture import satisfy_client_onboarding
    from models.mandates import Mandate as _Mandate

    satisfy_client_onboarding(session, session.get(_Mandate, mandate_id))
    session.commit()


@pytest.mark.usefixtures("assume_signable_decision")
def test_sign_document_preserves_initial_signed_at(session_factory, advisor_user, monkeypatch):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        doc = create_document(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=ContractDocumentCreate(
                document_type="Anlagestrategie",
                title="Strategie 2026",
            ),
            db=session,
            current_user=advisor_user,
        )
        # CERT-SIGNED-PUBLICATION-001: signiert wird nur das archivierte PDF.
        attach_archived_pdf(session, doc)
        # H8 C-2/C-5: Vertragsunterzeichnung erst nach Kundeninformation und KYC
        # (Testwerte, tests/client_onboarding_fixture.py).
        _satisfy_onboarding(session, mandate_id)
        timestamps = iter(
            [
                "2026-04-19T09:15:00.000Z",
                "2026-04-19T11:45:00.000Z",
            ]
        )
        monkeypatch.setattr(review_router, "_now", lambda: next(timestamps))

        first_sign = sign_document(
            mandate_id=mandate_id,
            doc_id=doc.id,
            body=ContractDocumentSign(
                signed_by_advisor=True,
                signature_image=_ADVISOR_SIGNATURE_PNG,
                signer_name="Anna Berater",
            ),
            request=_FakeSignRequest("10.0.0.5"),
            db=session,
            current_user=advisor_user,
        )
        first_signed_at = first_sign.signed_at
        first_status = first_sign.status

        # SIGN-IDENTITY-001: die Kundenrolle kann der Berater-Login nicht
        # mehr behaupten -- der zweite Aufruf aendert nichts.
        with pytest.raises(HTTPException) as exc_info:
            sign_document(
                mandate_id=mandate_id,
                doc_id=doc.id,
                body=ContractDocumentSign(
                    signed_by_client=True,
                    signature_image=_CLIENT_SIGNATURE_PNG,
                    signer_name="Daniel Kunde",
                ),
                request=_FakeSignRequest("10.0.0.9"),
                db=session,
                current_user=advisor_user,
            )
        assert exc_info.value.status_code == 403
        session.refresh(doc)

    assert first_signed_at == "2026-04-19T09:15:00.000Z"
    assert first_status == "Teilweise unterzeichnet"
    assert doc.signed_at == first_signed_at
    assert doc.updated_at == "2026-04-19T09:15:00.000Z"
    assert doc.signed_by_advisor == 1
    assert doc.signed_by_client == 0
    assert doc.status == "Teilweise unterzeichnet"
    # 2026-08-05 (User-Direktive, E-Signing): echtes Signatur-Artefakt pro
    # Unterzeichner wird gespeichert, nicht nur die Checkbox-Flags.
    assert doc.signature_advisor_image == _ADVISOR_SIGNATURE_PNG
    assert doc.signature_advisor_signer_name == "Anna Berater"
    assert doc.signature_advisor_signed_at == "2026-04-19T09:15:00.000Z"
    assert doc.signature_client_image is None
    assert doc.signature_client_signer_name is None


@pytest.mark.usefixtures("assume_signable_decision")
def test_sign_document_rejects_overwriting_an_existing_advisor_signature(session_factory, advisor_user, monkeypatch):
    """REC-006 (Codex-Audit 2026-08-25): ein zweiter Aufruf mit
    signed_by_advisor=True fuer dieselbe bereits signierte Seite muss
    abgelehnt werden -- vorher wurde Bild/Name/Zeitstempel/IP klaglos
    ueberschrieben."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        doc = create_document(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=ContractDocumentCreate(
                document_type="Anlagestrategie",
                title="Strategie 2026",
            ),
            db=session,
            current_user=advisor_user,
        )
        # CERT-SIGNED-PUBLICATION-001: signiert wird nur das archivierte PDF.
        attach_archived_pdf(session, doc)
        # H8 C-2/C-5: Vertragsunterzeichnung erst nach Kundeninformation und KYC
        # (Testwerte, tests/client_onboarding_fixture.py).
        _satisfy_onboarding(session, mandate_id)
        monkeypatch.setattr(review_router, "_now", lambda: "2026-04-19T09:15:00.000Z")

        sign_document(
            mandate_id=mandate_id,
            doc_id=doc.id,
            body=ContractDocumentSign(
                signed_by_advisor=True,
                signature_image=_ADVISOR_SIGNATURE_PNG,
                signer_name="Anna Berater",
            ),
            request=_FakeSignRequest("10.0.0.5"),
            db=session,
            current_user=advisor_user,
        )

        with pytest.raises(HTTPException) as exc_info:
            sign_document(
                mandate_id=mandate_id,
                doc_id=doc.id,
                body=ContractDocumentSign(
                    signed_by_advisor=True,
                    signature_image=_CLIENT_SIGNATURE_PNG,
                    signer_name="Jemand Anderes",
                ),
                request=_FakeSignRequest("10.0.0.99"),
                db=session,
                current_user=advisor_user,
            )
        assert exc_info.value.status_code == 409

        # Original-Signatur unangetastet.
        assert doc.signature_advisor_image == _ADVISOR_SIGNATURE_PNG
        assert doc.signature_advisor_signer_name == "Anna Berater"
        assert doc.signature_advisor_ip == "10.0.0.5"


def test_sign_document_rejects_overwriting_an_existing_client_signature(session_factory, advisor_user, monkeypatch):
    """Gegenprobe fuer die Kundenseite: eine Altbestand-Kundensignatur
    (vor SIGN-IDENTITY-001 erfasst) bleibt unangetastet."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        doc = create_document(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=ContractDocumentCreate(
                document_type="Anlagestrategie",
                title="Strategie 2026",
            ),
            db=session,
            current_user=advisor_user,
        )
        # CERT-SIGNED-PUBLICATION-001: signiert wird nur das archivierte PDF.
        attach_archived_pdf(session, doc)
        monkeypatch.setattr(review_router, "_now", lambda: "2026-04-19T09:15:00.000Z")

        # Altbestand: vor SIGN-IDENTITY-001 erfasste Kundensignatur.
        doc.signed_by_client = 1
        doc.signature_client_image = _CLIENT_SIGNATURE_PNG
        doc.signature_client_signer_name = "Daniel Kunde"
        doc.signature_client_signed_at = "2026-04-19T09:15:00.000Z"
        doc.signature_client_ip = "10.0.0.9"
        session.commit()

        with pytest.raises(HTTPException) as exc_info:
            sign_document(
                mandate_id=mandate_id,
                doc_id=doc.id,
                body=ContractDocumentSign(
                    signed_by_client=True,
                    signature_image=_ADVISOR_SIGNATURE_PNG,
                    signer_name="Jemand Anderes",
                ),
                request=_FakeSignRequest("10.0.0.100"),
                db=session,
                current_user=advisor_user,
            )
        assert exc_info.value.status_code == 403
        session.refresh(doc)

        # Original-Signatur unangetastet.
        assert doc.signature_client_image == _CLIENT_SIGNATURE_PNG
        assert doc.signature_client_signer_name == "Daniel Kunde"
        assert doc.signature_client_ip == "10.0.0.9"


def test_sign_document_requires_signature_image():
    with pytest.raises(Exception):
        ContractDocumentSign(signed_by_advisor=True, signature_image="", signer_name="Anna Berater")


def test_sign_document_rejects_non_image_data_uri():
    with pytest.raises(Exception):
        ContractDocumentSign(
            signed_by_advisor=True,
            signature_image="not-a-data-uri",
            signer_name="Anna Berater",
        )


def test_sign_document_rejects_both_signers_in_one_call():
    with pytest.raises(Exception):
        ContractDocumentSign(
            signed_by_advisor=True,
            signed_by_client=True,
            signature_image=_ADVISOR_SIGNATURE_PNG,
            signer_name="Anna Berater",
        )


def test_sign_document_rejects_neither_signer():
    with pytest.raises(Exception):
        ContractDocumentSign(signature_image=_ADVISOR_SIGNATURE_PNG, signer_name="Anna Berater")


def test_sign_document_rejects_blank_signer_name():
    with pytest.raises(Exception):
        ContractDocumentSign(
            signed_by_advisor=True, signature_image=_ADVISOR_SIGNATURE_PNG, signer_name="   ",
        )


def test_refresh_system_review_triggers_creates_review_and_goal_alerts(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=2,
        q_obligations_points=2,
        q_savings_points=3,
        q_wealth_points=3,
        investment_horizon_label="4 bis 5 Jahre",
        investment_horizon_years=4,
        q_investment_goal_points=2,
        q_risk_preference_points=2,
        q_risk_behavior_points=2,
        answers=complete_risk_questionnaire_answers(income=2, oblig=2, savings=1, wealth=1, horizon=2, goal=1, pref=1, behav=1),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-system-1",
                client_id=client_id,
                label="Depot Hauptbank",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=30000000,
                currency="CHF",
                alloc_equities_bps=5000,
                alloc_bonds_bps=3000,
                alloc_real_estate_bps=0,
                alloc_liquidity_bps=2000,
                alloc_alternatives_bps=0,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add(
            Goal(
                id="goal-risk-1",
                mandate_id=mandate_id,
                client_id=client_id,
                goal_family="Vermoegen",
                goal_type="Vermögensziel",
                label="Frühpensionierung",
                rank=1,
                goal_scope="Gesamtvermögen",
                value_mode="nominal",
                target_wealth_rappen=150000000,
                horizon_years=3,
                hardness="Hart",
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
        )
        refresh_system_review_triggers(session, mandate, advisor_user.id)
        session.commit()
        triggers = session.query(ReviewTrigger).filter(
            ReviewTrigger.mandate_id == mandate_id,
            ReviewTrigger.is_system == 1,
        ).all()

    names = {trigger.trigger_name for trigger in triggers}
    assert SYSTEM_TRIGGER_REVIEW in names
    assert SYSTEM_TRIGGER_GOALS in names
    review_trigger = next(trigger for trigger in triggers if trigger.trigger_name == SYSTEM_TRIGGER_REVIEW)
    assert review_trigger.frequency == "jährlich"
    goal_trigger = next(trigger for trigger in triggers if trigger.trigger_name == SYSTEM_TRIGGER_GOALS)
    assert goal_trigger.status != "Erledigt"
    assert "Fr" in (goal_trigger.triggered_value or "")


def test_refresh_system_review_triggers_ignores_legacy_raw_entry_type_for_review_anchor(session_factory, advisor_user):
    """REVIEW-STATE-001 (Codex-Audit 2026-08-27): dieser Test hiess urspruenglich
    `..._ignores_informal_notes_for_review_anchor` und bewies -- ungewollt --
    genau den gemeldeten Bug: er fuegte per direktem ORM-Insert den NICHT
    oeffentlichen Legacy-Wert "Beratungsprotokoll" ein (`AdvisoryEntryType`
    laesst diesen String gar nicht zu) und behauptete, das sei ein gueltiger
    Review-Anker. Nach dem Fix zaehlt "Beratungsprotokoll" NICHT mehr als
    Anker -- die Engine faellt korrekt auf `mandate.opened_at` ("2026-03-27",
    siehe seed_client_and_mandate) zurueck, nicht auf das Legacy-Datum. Ein
    zukuenftiger Migrationspfad fuer Altbestand ist explizit ein separater,
    operatorgebundener Schritt (siehe Fixvertrag im Audit), kein impliziter
    Taxonomie-Alias."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add_all(
            [
                AdvisoryLog(
                    id="advisory-log-review",
                    mandate_id=mandate_id,
                    entry_type="Beratungsprotokoll",
                    title="Jahresreview",
                    status="Empfohlen",
                    advisor_id=advisor_user.id,
                    client_signed=0,
                    entry_date="2026-04-10",
                    created_at="2026-04-10T10:00:00.000Z",
                    updated_at="2026-04-10T10:00:00.000Z",
                ),
                AdvisoryLog(
                    id="advisory-log-note",
                    mandate_id=mandate_id,
                    entry_type="Telefonnotiz",
                    title="Kurzes Telefonat",
                    status="Empfohlen",
                    advisor_id=advisor_user.id,
                    client_signed=0,
                    entry_date="2026-10-10",
                    created_at="2026-10-10T10:00:00.000Z",
                    updated_at="2026-10-10T10:00:00.000Z",
                ),
            ]
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        triggers = refresh_system_review_triggers(session, mandate, advisor_user.id)

    review_trigger = next(trigger for trigger in triggers if trigger.trigger_name == SYSTEM_TRIGGER_REVIEW)
    # Fallback auf mandate.opened_at ("2026-03-27") + 12 Monate -- NICHT das
    # Legacy-Eintragsdatum "2026-04-10".
    assert review_trigger.next_due_at == "2027-03-27"


def test_refresh_system_review_triggers_anchors_on_public_jahresreview_entry_type(session_factory, advisor_user):
    """REVIEW-STATE-001: ein ueber das oeffentliche AdvisoryEntryType-Schema
    zulaessiger "Jahresreview"-Eintrag MUSS den naechsten Jahrestermin exakt
    ankern -- das ist der eigentliche, vorher gebrochene Vertrag."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            AdvisoryLog(
                id="advisory-log-public-review",
                mandate_id=mandate_id,
                entry_type="Jahresreview",
                title="Jahresreview 2026",
                status="Empfohlen",
                advisor_id=advisor_user.id,
                client_signed=0,
                entry_date="2026-04-10",
                created_at="2026-04-10T10:00:00.000Z",
                updated_at="2026-04-10T10:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        triggers = refresh_system_review_triggers(session, mandate, advisor_user.id)

    review_trigger = next(trigger for trigger in triggers if trigger.trigger_name == SYSTEM_TRIGGER_REVIEW)
    assert review_trigger.next_due_at == "2027-04-10"


def test_refresh_system_review_triggers_ignores_superseded_review_anchor(session_factory, advisor_user):
    """REVIEW-STATE-001: ein durch ein Update ueberholter (superseded)
    Jahresreview-Eintrag darf NICHT mehr als Anker zaehlen -- nur der
    jeweils aktuelle Versionskopf (superseded_by_id IS NULL)."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        # Reihenfolge bewusst wie services/advisory_log_service.py::
        # supersede_advisory_log(): der Vorgaenger existiert zuerst
        # eigenstaendig, die neue Version referenziert ihn per supersedes_id,
        # erst danach wird der Vorgaenger per UPDATE auf superseded_by_id
        # gesetzt -- sonst wuerde die FK-PRAGMA (foreign_keys=ON) einen
        # zirkulaeren Insert ablehnen.
        v1 = AdvisoryLog(
            id="advisory-log-superseded",
            mandate_id=mandate_id,
            entry_type="Jahresreview",
            title="Jahresreview 2026 (v1)",
            status="Empfohlen",
            advisor_id=advisor_user.id,
            client_signed=0,
            entry_date="2026-09-01",
            version=1,
            created_at="2026-09-01T10:00:00.000Z",
            updated_at="2026-09-01T10:05:00.000Z",
        )
        session.add(v1)
        session.commit()
        session.add(
            AdvisoryLog(
                id="advisory-log-superseded-v2",
                mandate_id=mandate_id,
                entry_type="Jahresreview",
                title="Jahresreview 2026 (v2)",
                status="Empfohlen",
                advisor_id=advisor_user.id,
                client_signed=0,
                entry_date="2026-04-10",
                supersedes_id="advisory-log-superseded",
                version=2,
                created_at="2026-09-01T10:05:00.000Z",
                updated_at="2026-09-01T10:05:00.000Z",
            )
        )
        session.commit()
        v1.superseded_by_id = "advisory-log-superseded-v2"
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        triggers = refresh_system_review_triggers(session, mandate, advisor_user.id)

    review_trigger = next(trigger for trigger in triggers if trigger.trigger_name == SYSTEM_TRIGGER_REVIEW)
    # Anker ist der aktuelle Kopf (entry_date 2026-04-10), NICHT der
    # superseded Vorgaenger (entry_date 2026-09-01, waere per reiner
    # Datums-Sortierung "neuer" gewesen).
    assert review_trigger.next_due_at == "2027-04-10"


def test_refresh_system_review_triggers_raises_on_ambiguous_tied_anchors(session_factory, advisor_user):
    """REVIEW-STATE-001: zwei gleichrangige (identisches entry_date UND
    created_at) aktuelle Abschlussanker duerfen NICHT per Datenbank-
    Reihenfolge (".first()") stillschweigend aufgeloest werden."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add_all(
            [
                AdvisoryLog(
                    id="advisory-log-tied-a",
                    mandate_id=mandate_id,
                    entry_type="Jahresreview",
                    title="Jahresreview A",
                    status="Empfohlen",
                    advisor_id=advisor_user.id,
                    client_signed=0,
                    entry_date="2026-04-10",
                    created_at="2026-04-10T10:00:00.000Z",
                    updated_at="2026-04-10T10:00:00.000Z",
                ),
                AdvisoryLog(
                    id="advisory-log-tied-b",
                    mandate_id=mandate_id,
                    entry_type="Initialer Beratungsabschluss",
                    title="Jahresreview B",
                    status="Empfohlen",
                    advisor_id=advisor_user.id,
                    client_signed=0,
                    entry_date="2026-04-10",
                    created_at="2026-04-10T10:00:00.000Z",
                    updated_at="2026-04-10T10:00:00.000Z",
                ),
            ]
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        with pytest.raises(ReviewAnchorDataError):
            refresh_system_review_triggers(session, mandate, advisor_user.id)


def test_refresh_system_review_triggers_raises_on_invalid_persisted_anchor_date(session_factory, advisor_user):
    """REVIEW-STATE-001: ein beschaedigter/Raw-Legacy-Anker mit ungueltigem
    entry_date darf NICHT stillschweigend zu `today()` werden -- fail-closed
    statt eines plausibel wirkenden, aber falschen neuen Termins."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            AdvisoryLog(
                id="advisory-log-bad-date",
                mandate_id=mandate_id,
                entry_type="Jahresreview",
                title="Jahresreview mit kaputtem Datum",
                status="Empfohlen",
                advisor_id=advisor_user.id,
                client_signed=0,
                entry_date="not-a-date",
                created_at="2026-04-10T10:00:00.000Z",
                updated_at="2026-04-10T10:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        with pytest.raises(ReviewAnchorDataError):
            refresh_system_review_triggers(session, mandate, advisor_user.id)


def _seed_review_reuse_allocation(session, mandate_id, advisor_user):
    create_risk_assessment(
        request=_FakeSignRequest(),
        mandate_id=mandate_id,
        body=RiskAssessmentCreate(
            q_income_points=3,
            q_obligations_points=3,
            q_savings_points=6,
            q_wealth_points=6,
            investment_horizon_label="6 bis 7 Jahre",
            investment_horizon_years=6,
            q_investment_goal_points=3,
            q_risk_preference_points=3,
            q_risk_behavior_points=3,
            answers=complete_risk_questionnaire_answers(income=3, oblig=1, savings=2, wealth=2, horizon=3, goal=2, pref=2, behav=2),
        ),
        db=session,
        current_user=advisor_user,
    )
    session.add(
        TargetAllocation(
            id="allocation-review-reuse",
            mandate_id=mandate_id,
            version=1,
            is_current=1,
            target_equities_bps=6000,
            target_bonds_bps=3000,
            target_real_estate_bps=0,
            target_alternatives_bps=0,
            target_liquidity_bps=1000,
            band_equities_min_bps=5000,
            band_equities_max_bps=7000,
            band_bonds_min_bps=2000,
            band_bonds_max_bps=4000,
            band_real_estate_min_bps=0,
            band_real_estate_max_bps=0,
            band_alternatives_min_bps=0,
            band_alternatives_max_bps=0,
            band_liquidity_min_bps=0,
            band_liquidity_max_bps=2000,
            policy_id="policy-review-reuse",
            set_by=advisor_user.id,
            set_at="2026-03-27T00:00:00.000Z",
            created_at="2026-03-27T00:00:00.000Z",
            updated_at="2026-03-27T00:00:00.000Z",
        )
    )
    session.commit()


# GOAL-STATUS-BY-SUCCESS-001 (CIO-Entscheid #667): der Ziel-Trigger folgt der
# Zielerreichung (seit P5c: M-3-Status, keine Ampel), nicht mehr dem Mischwert
# achievement_score. Vorher stand hier nur {"achievement_score": 40}; jetzt
# belegen zwei Faelle, dass der Mischwert keine Rolle mehr spielt.
@pytest.mark.parametrize(
    "goal_row,expect_goal_trigger,expect_value",
    [
        # P5c / N-930-01: Trigger folgt dem M-3-Status ("nicht_erreichbar"), nicht der Ampel.
        # mcq4 (N1): der Review-Text formatiert die exakte Wahrscheinlichkeit ueber DIE
        # Anzeige (format_probability) -- wie der Payload sie neben dem Prozentfeld fuehrt.
        ({"label": "Fruehpensionierung", "achievement_score": 90, "success_probability_pct": 40,
          "success_probability": 0.4, "status": "nicht_erreichbar"}, True, "Fruehpensionierung: 40 %"),
        # P5c Fixrunde 1 / N-933-01 (CTO): nicht bewertbar ist keine Entwarnung.
        # Vorher hielt dieser Fall "kein Trigger" als Soll fest (Unter-Warnung).
        ({"label": "Fruehpensionierung", "achievement_score": 10, "success_probability_pct": 40,
          "status": "nicht_bewertbar"}, True, "Fruehpensionierung: nicht bewertbar"),
        ({"label": "Fruehpensionierung", "achievement_score": 10, "success_probability_pct": 60,
          "status": "unreliable"}, True, "Fruehpensionierung: nicht beurteilbar"),
        ({"label": "Fruehpensionierung", "achievement_score": 10, "success_probability_pct": 80,
          "status": "erreichbar"}, False, None),
        ({"label": "Fruehpensionierung", "achievement_score": 10, "success_probability_pct": 55,
          "status": "knapp"}, False, None),
    ],
)
def test_refresh_system_review_triggers_reuses_supplied_allocation_payload(session_factory, advisor_user, monkeypatch, goal_row, expect_goal_trigger, expect_value):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        _seed_review_reuse_allocation(session, mandate_id, advisor_user)
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()

        def _fail_rebuild(*args, **kwargs):
            raise AssertionError("payload should have been reused")

        monkeypatch.setattr(review_engine_module, "build_target_payload_from_allocation", _fail_rebuild)
        triggers = refresh_system_review_triggers(
            session,
            mandate,
            advisor_user.id,
            allocation_payload={
                "goal_analysis": [goal_row],
                "buckets": [
                    {"asset_class": "Aktien", "current_weight_bps": 6000, "band_min_bps": 5000, "band_max_bps": 7000},
                    {"asset_class": "Obligationen", "current_weight_bps": 3000, "band_min_bps": 2000, "band_max_bps": 4000},
                    {"asset_class": "Immobilien", "current_weight_bps": 0, "band_min_bps": 0, "band_max_bps": 0},
                    {"asset_class": "Alternative", "current_weight_bps": 0, "band_min_bps": 0, "band_max_bps": 0},
                    {"asset_class": "Liquiditaet", "current_weight_bps": 1000, "band_min_bps": 0, "band_max_bps": 2000},
                ],
            },
        )

    names = {trigger.trigger_name for trigger in triggers}
    assert SYSTEM_TRIGGER_REVIEW in names
    assert (SYSTEM_TRIGGER_GOALS in names) is expect_goal_trigger
    if expect_goal_trigger:
        goal_trigger = next(t for t in triggers if t.trigger_name == SYSTEM_TRIGGER_GOALS)
        assert goal_trigger.triggered_value == expect_value
        assert goal_trigger.triggered_notes == (
            "Mindestens ein Ziel ist laut Zielanalyse nicht erreichbar oder nicht bewertbar."
        )
        assert "45" not in goal_trigger.triggered_notes and "Ampel" not in goal_trigger.triggered_notes


def test_goal_attention_items_count_unassessable_goals_for_trigger_and_foundation():
    """N-933-01 (analog Foundation-Zaehler): eine Quelle fuer «gefaehrdet» --
    nicht erreichbar oder nicht bewertbar; nur erreichbar/knapp ist Entwarnung."""
    import inspect

    import services.foundation_example as foundation_example
    from services.review_engine import goal_attention_items

    goals = [{"goal_id": str(i), "status": status} for i, status in enumerate(
        ["erreichbar", "knapp", "nicht_erreichbar", "nicht_bewertbar", "unreliable",
         "ausserhalb_horizont", "legacy_aggregate_unknown", "", None])]
    assert [g["goal_id"] for g in goal_attention_items(goals)] == ["2", "3", "4", "5", "6", "7", "8"]
    assert goal_attention_items([]) == []
    src = inspect.getsource(foundation_example)
    assert "goal_path_at_risk_count = len(goal_attention_items(goal_analysis))" in src


def test_goal_trigger_stays_open_when_goals_become_unassessable(session_factory, advisor_user, monkeypatch):
    """P5c Fixrunde 1 / N-933-01 (Probe des Pruefers): offener Trigger, danach
    dasselbe Ziel (30 %) mit M-3 "nicht_bewertbar" -> der Trigger bleibt
    ausgeloest (vorher: "Erledigt" mit der falschen Notiz "kein Ziel unter 45%").
    Aufgeloest wird er erst, wenn alle Ziele bewertbar und erreichbar sind."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    buckets = [
        {"asset_class": "Aktien", "current_weight_bps": 6000, "band_min_bps": 5000, "band_max_bps": 7000},
        {"asset_class": "Obligationen", "current_weight_bps": 3000, "band_min_bps": 2000, "band_max_bps": 4000},
        {"asset_class": "Immobilien", "current_weight_bps": 0, "band_min_bps": 0, "band_max_bps": 0},
        {"asset_class": "Alternative", "current_weight_bps": 0, "band_min_bps": 0, "band_max_bps": 0},
        {"asset_class": "Liquiditaet", "current_weight_bps": 1000, "band_min_bps": 0, "band_max_bps": 2000},
    ]

    def _fail_rebuild(*args, **kwargs):
        raise AssertionError("payload should have been reused")

    monkeypatch.setattr(review_engine_module, "build_target_payload_from_allocation", _fail_rebuild)

    def _goal_trigger(session, status, pct=30, extra=None):
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        goals = [{"goal_id": "g1", "label": "Fruehpensionierung", "success_probability_pct": pct, "status": status}]
        goals += list(extra or [])
        refresh_system_review_triggers(
            session, mandate, advisor_user.id,
            allocation_payload={"goal_analysis": goals, "buckets": buckets},
        )
        session.flush()
        return session.query(ReviewTrigger).filter(
            ReviewTrigger.mandate_id == mandate_id,
            ReviewTrigger.trigger_name == SYSTEM_TRIGGER_GOALS,
        ).one()

    with session_factory() as session:
        _seed_review_reuse_allocation(session, mandate_id, advisor_user)
        first = _goal_trigger(session, "nicht_erreichbar")
        assert first.status == "Ausgelöst"
        second = _goal_trigger(session, "nicht_bewertbar")
        assert second.status == "Ausgelöst"
        assert second.triggered_value == "Fruehpensionierung: nicht bewertbar"
        assert "45" not in (second.triggered_notes or "")
        # Ein bewertbares, erreichbares Ziel neben einem nicht bewertbaren loest nicht auf.
        third = _goal_trigger(session, "erreichbar", pct=85, extra=[
            {"goal_id": "g2", "label": "Ausbildung", "success_probability_pct": None, "status": "nicht_bewertbar"}])
        assert third.status == "Ausgelöst"
        assert third.triggered_value == "Ausbildung: nicht bewertbar"
        resolved = _goal_trigger(session, "erreichbar", pct=85)
        assert resolved.status == "Erledigt"
        assert resolved.triggered_notes == (
            "Systempruefung: alle Ziele laut Zielanalyse bewertbar, keines nicht erreichbar."
        )


def test_refresh_system_review_triggers_treats_zero_bands_as_upper_limit(session_factory, advisor_user):
    """KN3-B Nachtrag 2 (CTO-Entscheid): Band 0/0 ist "Obergrenze 0", nicht
    "nicht konfiguriert" (core/band_rule.py). Vorher pinnte dieser Test das
    Gegenteil ("ignores_unconfigured_zero_bands"). Die Soll-Allokation kann 0/0
    nur bei Ziel 0 tragen (CHECK band_min <= target <= band_max); 5 % in einem
    0/0-Band sind also ein vom Profil ausgeschlossener Bestand. Nur eine fehlende
    Bandangabe ist nicht bewertbar und loest keinen Trigger aus."""
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=RiskAssessmentCreate(
                q_income_points=3,
                q_obligations_points=3,
                q_savings_points=6,
                q_wealth_points=6,
                investment_horizon_label="6 bis 7 Jahre",
                investment_horizon_years=6,
                q_investment_goal_points=3,
                q_risk_preference_points=3,
                q_risk_behavior_points=3,
                answers=complete_risk_questionnaire_answers(income=3, oblig=1, savings=2, wealth=2, horizon=3, goal=2, pref=2, behav=2),
            ),
            db=session,
            current_user=advisor_user,
        )
        session.add(
            OptimizerPolicy(
                id="policy-zero-band-1",
                policy_name="Zero Band Policy",
                valid_from="2026-01-01",
                created_by=advisor_user.id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add(
            TargetAllocation(
                id="allocation-zero-band-1",
                mandate_id=mandate_id,
                version=1,
                is_current=1,
                target_equities_bps=6000,
                target_bonds_bps=3000,
                target_real_estate_bps=0,
                target_alternatives_bps=0,
                target_liquidity_bps=1000,
                band_equities_min_bps=5000,
                band_equities_max_bps=7000,
                band_bonds_min_bps=2000,
                band_bonds_max_bps=4000,
                band_real_estate_min_bps=0,
                band_real_estate_max_bps=0,
                band_alternatives_min_bps=0,
                band_alternatives_max_bps=0,
                band_liquidity_min_bps=0,
                band_liquidity_max_bps=2000,
                policy_id="policy-zero-band-1",
                set_by=advisor_user.id,
                set_at="2026-03-27T00:00:00.000Z",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()

        triggers = refresh_system_review_triggers(
            session,
            mandate,
            advisor_user.id,
            allocation_payload={
                "goal_analysis": [],
                "buckets": [
                    {"asset_class": "Aktien", "current_weight_bps": 6000, "band_min_bps": 5000, "band_max_bps": 7000},
                    {"asset_class": "Alternative", "current_weight_bps": 500, "band_min_bps": 0, "band_max_bps": 0},
                    {"asset_class": "Immobilien", "current_weight_bps": 0, "band_min_bps": 0, "band_max_bps": 0},
                    {"asset_class": "Liquiditaet", "current_weight_bps": 3500},  # ohne Band: nicht bewertbar
                ],
            },
        )

    drift_trigger = next((trigger for trigger in triggers if trigger.trigger_name == SYSTEM_TRIGGER_DRIFT), None)
    assert drift_trigger is not None and drift_trigger.status == "Ausgelöst"
    # Nur Alternative (5 % ueber Obergrenze 0) -- nicht Immobilien (0 %) und nicht
    # die Liquiditaet ohne Bandangabe.
    assert drift_trigger.threshold_bps == 500


def test_refresh_system_review_triggers_resolves_drift_when_portfolio_returns_inside_bands(session_factory, advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    payload = RiskAssessmentCreate(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        investment_horizon_years=15,
        q_investment_goal_points=4,
        q_risk_preference_points=4,
        q_risk_behavior_points=4,
        answers=complete_risk_questionnaire_answers(),
    )

    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=payload,
            db=session,
            current_user=advisor_user,
        )
        session.add(
            WealthPosition(
                id="depot-drift-1",
                client_id=client_id,
                label="Depot Drift",
                position_type="Depot",
                assignment="Beratungsvermögen",
                current_value_rappen=80000000,
                currency="CHF",
                alloc_equities_bps=10000,
                alloc_bonds_bps=0,
                alloc_real_estate_bps=0,
                alloc_liquidity_bps=0,
                alloc_alternatives_bps=0,
                is_active=1,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        allocation_result = generate_target_allocation(
            db=session,
            mandate=mandate,
            user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {}, "geo": {}, "assetClasses": {}},
        )
        refresh_system_review_triggers(session, mandate, advisor_user.id)
        session.flush()
        drift_trigger = session.query(ReviewTrigger).filter(
            ReviewTrigger.mandate_id == mandate_id,
            ReviewTrigger.trigger_name == SYSTEM_TRIGGER_DRIFT,
            ReviewTrigger.is_system == 1,
        ).one()
        assert drift_trigger.status != "Erledigt"
        position = session.query(WealthPosition).filter(WealthPosition.id == "depot-drift-1").one()
        target = allocation_result["target_allocation"]
        position.alloc_equities_bps = int(target.target_equities_bps)
        position.alloc_bonds_bps = int(target.target_bonds_bps)
        position.alloc_real_estate_bps = int(target.target_real_estate_bps)
        position.alloc_liquidity_bps = int(target.target_liquidity_bps)
        position.alloc_alternatives_bps = int(target.target_alternatives_bps)
        session.flush()
        refresh_system_review_triggers(session, mandate, advisor_user.id)
        session.commit()
        resolved_trigger = session.query(ReviewTrigger).filter(
            ReviewTrigger.mandate_id == mandate_id,
            ReviewTrigger.trigger_name == SYSTEM_TRIGGER_DRIFT,
            ReviewTrigger.is_system == 1,
        ).one()

    assert resolved_trigger.status == "Erledigt"


def test_generate_recommendation_run_endpoint_reuses_result_allocation_payload(session_factory, advisor_user, monkeypatch):
    _, mandate_id = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.add(
            OptimizerPolicy(
                id="policy-rec-refresh-1",
                policy_name="Recommendation Policy",
                valid_from="2026-01-01",
                created_by=advisor_user.id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        captured: dict[str, object] = {}
        fake_payload = {
            "goal_analysis": [{"label": "Rente", "achievement_score": 80}],
            "buckets": [{"asset_class": "Aktien", "current_weight_bps": 6000, "band_min_bps": 5000, "band_max_bps": 7000}],
        }

        def fake_generate_recommendation_run(*, db, mandate, user_id, preferences, target_allocation_id, run_type, depot_bank):
            run = RecommendationRun(
                id="run-rec-refresh-1",
                mandate_id=mandate.id,
                client_id=mandate.client_id,
                policy_id="policy-rec-refresh-1",
                capital_market_assumptions_id="cma-rec-refresh-1",
                run_type=run_type,
                objective_summary="Test Recommendation",
                optimizer_version="test",
                weighting_regime="test",
                fee_assumptions_json="{}",
                other_assets_included=1,
                result_status="Final",
                created_by=user_id,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
            db.add(run)
            db.flush()
            return {"run": run, "allocation_payload": fake_payload}

        def fake_refresh(db, mandate, user_id, allocation_payload=None):
            captured["allocation_payload"] = allocation_payload
            return []

        monkeypatch.setattr(review_router, "generate_recommendation_run", fake_generate_recommendation_run)
        # ELIG-GATE-001: Gate ist Default AN; dieser Test prueft nur das Payload-Plumbing.
        monkeypatch.setattr(review_router, "audit_mandate_suitability", lambda db, mandate: {"is_compliant": True})
        monkeypatch.setattr(review_router, "refresh_system_review_triggers", fake_refresh)

        result = generate_recommendation_run_endpoint(
            request=_FakeSignRequest(),
            mandate_id=mandate_id,
            body=RecommendationGenerateRequest(),
            db=session,
            current_user=advisor_user,
        )

    assert captured["allocation_payload"] == fake_payload
    assert result["run"].id == "run-rec-refresh-1"


def test_access_helpers_block_foreign_client_and_mandate(session_factory, advisor_user, other_advisor_user):
    seed_client_and_mandate(session_factory, advisor_user)
    foreign_client_id, foreign_mandate_id = seed_foreign_client_and_mandate(session_factory, other_advisor_user)

    with session_factory() as session:
        with pytest.raises(HTTPException) as client_exc:
            get_client_for_user_or_404(foreign_client_id, session, advisor_user)
        with pytest.raises(HTTPException) as mandate_exc:
            get_mandate_for_user_or_404(foreign_mandate_id, session, advisor_user)

    assert client_exc.value.status_code == 404
    assert mandate_exc.value.status_code == 404


def test_dashboard_summary_and_active_triggers_are_scoped_to_advisor(session_factory, advisor_user, other_advisor_user):
    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    foreign_client_id, foreign_mandate_id = seed_foreign_client_and_mandate(session_factory, other_advisor_user)

    with session_factory() as session:
        session.execute(
            text(
                """
                CREATE VIEW v_client_wealth_summary AS
                SELECT
                    c.id AS client_id,
                    TRIM(COALESCE(c.first_name, '') || ' ' || COALESCE(c.last_name, '')) AS client_name,
                    10000 AS gross_wealth_rappen,
                    0 AS liabilities_rappen,
                    10000 AS net_worth_rappen,
                    10000 AS advisory_wealth_rappen
                FROM clients c
                WHERE c.deleted_at IS NULL
                """
            )
        )
        session.execute(
            text(
                """
                CREATE VIEW v_active_triggers AS
                SELECT
                    rt.id AS id,
                    rt.mandate_id AS mandate_id,
                    rt.trigger_name AS trigger_name,
                    rt.status AS status,
                    TRIM(COALESCE(c.first_name, '') || ' ' || COALESCE(c.last_name, '')) AS client_name,
                    m.mandate_number AS mandate_number
                FROM review_triggers rt
                JOIN mandates m ON m.id = rt.mandate_id
                JOIN clients c ON c.id = m.client_id
                WHERE rt.deleted_at IS NULL
                """
            )
        )
        session.add(
            ReviewTrigger(
                id="trigger-own-1",
                mandate_id=mandate_id,
                trigger_type="Zeit",
                trigger_name="Eigen",
                status="Ausgelöst",
                is_system=0,
                calendar_exported=0,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.add(
            ReviewTrigger(
                id="trigger-foreign-1",
                mandate_id=foreign_mandate_id,
                trigger_type="Zeit",
                trigger_name="Fremd",
                status="Ausgelöst",
                is_system=0,
                calendar_exported=0,
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        summary = dashboard_summary(db=session, current_user=advisor_user)
        triggers = active_triggers(db=session, current_user=advisor_user)

    assert [item["client_id"] for item in summary["clients"]] == [client_id]
    assert summary["active_alerts"] == 1
    assert [item["mandate_id"] for item in triggers] == [mandate_id]
    assert foreign_client_id not in [item["client_id"] for item in summary["clients"]]
    assert foreign_mandate_id not in [item["mandate_id"] for item in triggers]


def test_dashboard_summary_defaults_null_wealth_values_to_zero(session_factory, advisor_user):
    client_id, _ = seed_client_and_mandate(session_factory, advisor_user)

    with session_factory() as session:
        session.execute(
            text(
                """
                CREATE VIEW v_client_wealth_summary AS
                SELECT
                    c.id AS client_id,
                    TRIM(COALESCE(c.first_name, '') || ' ' || COALESCE(c.last_name, '')) AS client_name,
                    NULL AS net_worth_rappen,
                    NULL AS advisory_wealth_rappen
                FROM clients c
                WHERE c.deleted_at IS NULL
                """
            )
        )
        session.execute(
            text(
                """
                CREATE VIEW v_active_triggers AS
                SELECT
                    '' AS id,
                    '' AS mandate_id,
                    '' AS trigger_name,
                    '' AS status,
                    '' AS client_name,
                    '' AS mandate_number
                WHERE 1 = 0
                """
            )
        )
        session.commit()

        summary = dashboard_summary(db=session, current_user=advisor_user)

    assert [item["client_id"] for item in summary["clients"]] == [client_id]
    assert summary["clients"][0]["net_worth_chf"] == 0
    assert summary["clients"][0]["advisory_wealth_chf"] == 0
    assert summary["active_alerts"] == 0


def test_get_adviser_registration_only_allows_self_or_admin(session_factory, advisor_user, other_advisor_user):
    seed_client_and_mandate(session_factory, advisor_user)
    seed_foreign_client_and_mandate(session_factory, other_advisor_user)

    with session_factory() as session:
        session.add(
            AdviserRegistration(
                id="reg-foreign-1",
                user_id=other_advisor_user.id,
                register_body="FINMA Beraterregister",
                register_status="Aktiv",
                created_at="2026-03-27T00:00:00.000Z",
                updated_at="2026-03-27T00:00:00.000Z",
            )
        )
        session.commit()

        with pytest.raises(HTTPException) as exc:
            get_adviser_registration(
                user_id=other_advisor_user.id,
                db=session,
                current_user=advisor_user,
            )

    assert exc.value.status_code == 403


@pytest.mark.usefixtures("assume_published_allocation")
def test_snapshot_endpoints_block_foreign_mandate_access(session_factory, advisor_user, other_advisor_user):
    seed_client_and_mandate(session_factory, advisor_user)
    _, foreign_mandate_id = seed_foreign_client_and_mandate(session_factory, other_advisor_user)
    snapshot_payload = StrategySnapshotCreate(
        snapshot_date="2026-04-20",
        advisory_assets_rappen=50000000,
        risk_profile_score=60,
        risk_profile_label="Ausgewogen",
        soll_equities_bps=5000,
        soll_bonds_bps=3000,
        soll_real_estate_bps=1000,
        soll_liquidity_bps=1000,
        soll_alternatives_bps=0,
        band_equities_lo_bps=4000,
        band_equities_hi_bps=6000,
        band_bonds_lo_bps=2000,
        band_bonds_hi_bps=4000,
        band_real_estate_lo_bps=0,
        band_real_estate_hi_bps=2000,
        band_liquidity_lo_bps=0,
        band_liquidity_hi_bps=2000,
        band_alternatives_lo_bps=0,
        band_alternatives_hi_bps=1000,
    )

    with session_factory() as session:
        created = create_snapshot(
            mandate_id=foreign_mandate_id,
            body=snapshot_payload,
            request=_FakeSignRequest(),
            db=session,
            current_user=other_advisor_user,
        )

        assert created.mandate_id == foreign_mandate_id
        audit_entry = session.query(AuditLog).filter(
            AuditLog.table_name == "strategy_snapshots",
            AuditLog.record_id == created.id,
            AuditLog.action == "CREATE",
        ).one()
        assert audit_entry.user_id == other_advisor_user.id
        assert audit_entry.mandate_id == foreign_mandate_id

        with pytest.raises(HTTPException) as create_exc:
            create_snapshot(
                mandate_id=foreign_mandate_id,
                body=snapshot_payload,
                request=_FakeSignRequest(),
                db=session,
                current_user=advisor_user,
            )
        with pytest.raises(HTTPException) as list_exc:
            list_snapshots(
                mandate_id=foreign_mandate_id,
                db=session,
                current_user=advisor_user,
            )
        with pytest.raises(HTTPException) as drift_exc:
            get_drift(
                mandate_id=foreign_mandate_id,
                db=session,
                current_user=advisor_user,
            )

    assert create_exc.value.status_code == 404
    assert list_exc.value.status_code == 404
    assert drift_exc.value.status_code == 404


def test_fzk_risk_assessment_override_rejects_scores_above_cap(session_factory, advisor_user):
    now = "2026-03-27T00:00:00.000Z"
    with session_factory() as session:
        session.add(
            User(
                id=advisor_user.id,
                username=advisor_user.username,
                password_hash=advisor_user.password_hash,
                full_name=advisor_user.full_name,
                role=advisor_user.role,
                is_active=advisor_user.is_active,
                created_at=advisor_user.created_at,
                updated_at=advisor_user.updated_at,
            )
        )
        session.add(
            Client(
                id="client-fzk-1",
                client_number="C-FZK-001",
                first_name="Fritz",
                last_name="Zukunft",
                country_of_residence="CH",
                language="DE",
                household_type="Einzelperson",
                client_classification="Privatkunde",
                is_professional_opt_out=0,
                is_qualified_investor=0,
                advisor_id=advisor_user.id,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            Mandate(
                id="mandate-fzk-1",
                client_id="client-fzk-1",
                mandate_number="M-FZK-001",
                mandate_type="FZK",
                status="Aktiv",
                base_currency="CHF",
                advisory_language="DE",
                opened_at="2026-03-27",
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()

        assessment = create_risk_assessment(
            request=_FakeSignRequest(),
            mandate_id="mandate-fzk-1",
            body=RiskAssessmentCreate(
                q_income_points=4,
                q_obligations_points=4,
                q_savings_points=12,
                q_wealth_points=12,
                investment_horizon_label="Mehr als 12 Jahre",
                investment_horizon_years=15,
                q_investment_goal_points=4,
                q_risk_preference_points=4,
                q_risk_behavior_points=4,
                answers=complete_risk_questionnaire_answers(),
            ),
            db=session,
            current_user=advisor_user,
        )

        with pytest.raises(HTTPException) as exc:
            override_risk_assessment(
                mandate_id="mandate-fzk-1",
                ra_id=assessment.id,
                request=_FakeSignRequest(),
                body=RiskAssessmentOverride(
                    override_score_x10=80,
                    override_profile=profile_for_score_x10(80),
                    override_reason="Test-Override ueber dem FZK-Cap",
                ),
                db=session,
                current_user=advisor_user,
            )

        session.refresh(assessment)

    assert exc.value.status_code == 422
    assert "FZK" in exc.value.detail
    assert assessment.is_overridden == 0
    assert assessment.override_score_x10 is None


from tests.property_gate_support import property_advanced_mechanics_enabled  # noqa: E402,F401  (K1)
