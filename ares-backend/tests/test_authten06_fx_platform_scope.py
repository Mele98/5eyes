"""AUTH-TEN-06 (Codex-Audit 2026-08-25): FX-Kurse (models/fx_rate.py,
asset_class_fx_history) sind GLOBAL -- sie wirken auf ALLE Tenants, nicht
nur den des aendernden Users. require_advisor (PUT /fx-rates) bzw.
require_admin (POST /admin/system/fx-rates/refresh-now) liessen bisher
JEDEN Berater bzw. jeden firmengebundenen Admin diese globalen Kurse
aendern -- in einer echten Multi-Tenant-Installation eine Firma-A-User-
aendert-globale-Daten-Luecke.

Verifiziert:
  - strict_tenant_isolation=True: advisor/admin -> 403 auf beiden Endpoints.
  - strict_tenant_isolation=True: super_admin/portfolio_management -> 200.
  - Tier-1 Default (kein strict_tenant_isolation): advisor/admin bleiben
    wie bisher erlaubt (Zero-Regression fuer die echte Produktivinstanz).
"""
from __future__ import annotations

import datetime
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db
from main import app
from services.auth import get_current_user


def _now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'authten06_fx.db'}",
        connect_args={"check_same_thread": False},
    )
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield SF
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _user(role: str):
    return SimpleNamespace(
        id=f"{role}-authten06", full_name=f"{role} AUTHTEN06", email=f"{role}@test.local", role=role,
    )


@pytest.fixture()
def client(session_factory):
    def override_db():
        with session_factory() as s:
            yield s
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _login_as(role: str):
    app.dependency_overrides[get_current_user] = lambda: _user(role)


_PUT_PAYLOAD = {"rates": [{"currency": "EUR", "rate": 0.95, "confirm_current": True}]}  # N-909-11: Wert = Ersatzkurs -> ausdruecklich geprueft


# ---------------------------------------------------------------------------
# PUT /fx-rates
# ---------------------------------------------------------------------------

def test_advisor_blocked_from_upsert_fx_rates_when_strict_tenant_isolation(client, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _login_as("advisor")
    resp = client.put("/fx-rates", json=_PUT_PAYLOAD)
    assert resp.status_code == 403, resp.text


def test_admin_blocked_from_upsert_fx_rates_when_strict_tenant_isolation(client, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _login_as("admin")
    resp = client.put("/fx-rates", json=_PUT_PAYLOAD)
    assert resp.status_code == 403, resp.text


def test_super_admin_still_allowed_to_upsert_fx_rates_when_strict_tenant_isolation(client, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _login_as("super_admin")
    resp = client.put("/fx-rates", json=_PUT_PAYLOAD)
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("strict", [True, False])
def test_portfolio_management_never_upserts_fx_rates(client, monkeypatch, strict):
    """Codex H-287 (B9): FX bleibt dem Portfolio Management gesperrt -- in
    beiden Betriebsarten (strengere Matrix bis zum schriftlichen
    Owner-Entscheid; vorher im Mehrfirmenbetrieb 200)."""
    from config import settings
    from models.fx_rate import FXRate
    monkeypatch.setattr(settings, "strict_tenant_isolation", strict)
    _login_as("portfolio_management")
    resp = client.put("/fx-rates", json=_PUT_PAYLOAD)
    assert resp.status_code == 403, resp.text
    assert "Portfolio Management" in resp.json()["detail"]
    override = app.dependency_overrides[get_db]
    db = next(override())
    assert db.query(FXRate).count() == 0


def test_advisor_passes_the_route_gate_but_cannot_change_fx_rates_on_tier1_default(client):
    """Tier-1 (kein strict_tenant_isolation): die Routensperre laesst den
    Berater weiterhin durch (Bestaetigung eines bestehenden Kurses, K2
    E2E-04), eine Kursaenderung -- hier der erste belegte EUR-Kurs anstelle
    des Ersatzkurses -- ist seit H285-10 aber Admin-Sache (403 im Handler)."""
    _login_as("advisor")
    resp = client.put("/fx-rates", json=_PUT_PAYLOAD)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["reason_code"] == "FX_RATE_CHANGE_ADMIN_ONLY"


def test_admin_still_allowed_to_upsert_fx_rates_on_tier1_default(client):
    _login_as("admin")
    resp = client.put("/fx-rates", json=_PUT_PAYLOAD)
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# POST /admin/system/fx-rates/refresh-now
# ---------------------------------------------------------------------------

def _patch_refresh(monkeypatch):
    import services.fx_rate_daily_refresh as fxr
    monkeypatch.setattr(
        fxr, "run_daily_fx_refresh",
        lambda db: {
            "status": "ok", "scope": "fx_only",
            "started_at": "2026-08-25T10:00:00.000Z",
            "finished_at": "2026-08-25T10:00:01.000Z",
            "duration_seconds": 1.0, "fx_added": 3, "errors": [],
        },
    )


def test_advisor_blocked_from_refresh_now_when_strict_tenant_isolation(client, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _patch_refresh(monkeypatch)
    _login_as("advisor")
    resp = client.post("/admin/system/fx-rates/refresh-now")
    assert resp.status_code == 403, resp.text


def test_admin_blocked_from_refresh_now_when_strict_tenant_isolation(client, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _patch_refresh(monkeypatch)
    _login_as("admin")
    resp = client.post("/admin/system/fx-rates/refresh-now")
    assert resp.status_code == 403, resp.text


def test_super_admin_still_allowed_to_refresh_now_when_strict_tenant_isolation(client, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _patch_refresh(monkeypatch)
    _login_as("super_admin")
    resp = client.post("/admin/system/fx-rates/refresh-now")
    assert resp.status_code == 200, resp.text


def test_portfolio_management_never_triggers_global_refresh_now(client, monkeypatch):
    """H-212 C-H212-956-02: globale Ops-Trigger nie fuer Portfolio Management
    (firmengebundene Rolle, mandantenuebergreifende Wirkung) -- auch nicht im
    Mehrfirmenbetrieb; dort bleibt der Plattformbetreiber zustaendig."""
    from config import settings
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _patch_refresh(monkeypatch)
    _login_as("portfolio_management")
    resp = client.post("/admin/system/fx-rates/refresh-now")
    assert resp.status_code == 403, resp.text
    _login_as("super_admin")
    assert client.post("/admin/system/fx-rates/refresh-now").status_code == 200


def test_admin_still_allowed_to_refresh_now_on_tier1_default(client, monkeypatch):
    """Zero-Regression: Tier-1 (kein strict_tenant_isolation) -- Endpoint
    blieb bisher require_admin, bleibt fuer admin weiterhin erlaubt."""
    _patch_refresh(monkeypatch)
    _login_as("admin")
    resp = client.post("/admin/system/fx-rates/refresh-now")
    assert resp.status_code == 200, resp.text


def test_advisor_still_blocked_from_refresh_now_on_tier1_default(client, monkeypatch):
    """Zero-Regression: anders als PUT /fx-rates (vorher require_advisor)
    war dieser Ops-Endpoint schon immer require_admin -- advisor war auf
    Tier-1 nie erlaubt und bleibt es auch mit dem neuen Dependency nicht
    (require_admin_or_platform_scope_for_global_reference_data haelt die
    urspruengliche admin/super_admin-Basis exakt bei, keine Erweiterung)."""
    _patch_refresh(monkeypatch)
    _login_as("advisor")
    resp = client.post("/admin/system/fx-rates/refresh-now")
    assert resp.status_code == 403, resp.text
