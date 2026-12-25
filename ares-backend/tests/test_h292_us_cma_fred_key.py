"""H-292 (Testumgebung 20.12.2026): US-CMA ohne FRED_API_KEY endete mit HTTP 500.

Ursache: _build_fred_provider() baute den FRED-Provider auch ohne Schluessel;
der erste Serienabruf warf einen rohen ProviderError ("FRED: kein API-Key
konfiguriert"), den niemand abbildete -> 500.

Fix: fail-closed VOR jedem Abruf mit DomainError
MARKET_DATA_SOURCE_NOT_CONFIGURED (HTTP 503, wie andere fehlende
Pflichtkonfiguration), deutscher Klartext fuer die Oberflaeche
(``message [CODE]``) und ``missing_setting`` fuer den Admin.
Kein Netz: ohne Schluessel darf gar kein Abruf stattfinden.
"""
from __future__ import annotations

import datetime
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
import services.jurisdiction.data_pipeline as dp  # noqa: E402
from core.reason_codes import DomainError  # noqa: E402
from models.allocation import CapitalMarketAssumption  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.market_data.macro import FREDMacroProvider  # noqa: E402


@pytest.fixture()
def no_network(monkeypatch):
    calls = []

    def _forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("ohne FRED_API_KEY darf kein Abruf stattfinden")

    monkeypatch.setattr("requests.get", _forbidden)
    monkeypatch.setattr("requests.sessions.Session.request", _forbidden)
    return calls


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_fred_key_is_a_typed_configuration_error(monkeypatch, no_network, value):
    # Integration #1094 x #1120: der Schluessel kommt nur noch vom Aufrufer
    # (settings.fred_api_key); auch ein gesetzter Umgebungswert hilft nicht.
    monkeypatch.setenv("FRED_API_KEY", "nur-in-der-umgebung")
    with pytest.raises(DomainError) as info:
        dp.fetch_yield_curve_for_jurisdiction("US", fred_api_key=value)
    err = info.value
    assert err.reason_code == "MARKET_DATA_SOURCE_NOT_CONFIGURED"
    assert err.http_status == 503
    assert err.extra == {"data_source": "fred", "missing_setting": "FRED_API_KEY"}
    assert err.message.startswith("Datenquelle nicht konfiguriert: FRED_API_KEY fehlt.")
    assert no_network == []


def test_configured_fred_key_builds_the_provider(monkeypatch):
    provider = dp._build_fred_provider(api_key="  test-key  ")
    assert isinstance(provider, FREDMacroProvider)
    assert provider.is_healthy() is True


@pytest.fixture()
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h292_us.db'}",
                           connect_args={"check_same_thread": False})
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    now = datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")
    with SF() as s:
        s.add(Tenant(id="main", display_name="main", slug="main", hosting_tier="tier1",
                     license_status="active", is_active=1, created_at=now, updated_at=now))
        s.add(User(id="pm-a", username="pm-a", password_hash="h", full_name="PM A",
                   role="portfolio_management", is_active=1, tenant_id="main",
                   created_at=now, updated_at=now))
        s.commit()

    def override_db():
        with SF() as s:
            yield s

    user = User(id="pm-a", username="pm-a", password_hash="h", full_name="PM A",
                role="portfolio_management", is_active=1, tenant_id="main")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c, SF
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_us_compute_candidate_without_fred_key_is_503_not_500(client, monkeypatch, no_network):
    c, SF = client
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    import database  # Integration #1094 x #1120: Router liest settings.fred_api_key
    monkeypatch.setattr(database.settings, "fred_api_key", None)
    resp = c.post("/jurisdictions/US/cma/compute-candidate")
    assert resp.status_code == 503, resp.text
    detail = resp.json()["detail"]
    assert detail["reason_code"] == "MARKET_DATA_SOURCE_NOT_CONFIGURED"
    assert detail["missing_setting"] == "FRED_API_KEY"
    assert "FRED_API_KEY fehlt" in detail["message"]
    assert "Schlüssel" in detail["message"]  # deutscher Klartext mit Umlauten
    assert no_network == []
    with SF() as s:
        assert s.query(CapitalMarketAssumption).count() == 0
