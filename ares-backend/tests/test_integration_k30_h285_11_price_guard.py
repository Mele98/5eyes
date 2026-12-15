"""Integration K-30 x H285-11 (Probe-Stand 2026-12-15): Sperre der Preis-Pipeline.

K-30 (#1026) band die Preis-Routen an ``require_installation_operator`` (baut
auf ``require_admin`` auf); H285-11 (#1073) oeffnete sie dem Portfolio
Management ueber ``require_product_data_manager``. Zusammen gilt beides:

- Einzelfirmenbetrieb: Firmen-Admin und Portfolio Management (H285-11).
- Mehrfirmenbetrieb: nur der Plattformbetreiber (K-30) -- die Pipeline kennt
  keinen Firmenfilter.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import config
from services.auth import (
    INSTALLATION_OPERATOR_REQUIRED_DETAIL,
    require_price_pipeline_operator,
    require_product_data_manager,
)


def _user(role: str, tenant_id: str | None = "tenant-a"):
    return SimpleNamespace(id=f"int-{role}", role=role, is_active=1, tenant_id=tenant_id)


def _mode(monkeypatch, multi: bool) -> None:
    monkeypatch.setattr(config.settings, "strict_tenant_isolation", multi, raising=False)
    monkeypatch.setattr(config.settings, "deployment_tier", "tier2" if multi else "tier1", raising=False)
    monkeypatch.setattr(config.settings, "tenancy_mode", "multi" if multi else "single", raising=False)


def _admitted(role: str) -> bool:
    user = _user(role)
    try:
        require_product_data_manager(current_user=user)  # vorgelagerte Abhaengigkeit der Route
        require_price_pipeline_operator(current_user=user)
    except HTTPException as exc:
        assert exc.status_code == 403
        return False
    return True


@pytest.mark.parametrize("role,expected", [
    ("admin", True), ("portfolio_management", True),
    ("advisor", False), ("readonly", False), ("compliance_reviewer", False), ("client", False),
    ("super_admin", False),
])
def test_single_company_admin_and_portfolio_management_run_the_price_pipeline(monkeypatch, role, expected):
    _mode(monkeypatch, False)
    assert _admitted(role) is expected


@pytest.mark.parametrize("role,expected", [
    ("super_admin", True),
    ("admin", False), ("portfolio_management", False),
    ("advisor", False), ("readonly", False), ("compliance_reviewer", False), ("client", False),
])
def test_multi_company_only_the_platform_operator_runs_the_price_pipeline(monkeypatch, role, expected):
    _mode(monkeypatch, True)
    assert _admitted(role) is expected


def test_refusal_in_multi_company_mode_names_the_platform_operator(monkeypatch):
    _mode(monkeypatch, True)
    with pytest.raises(HTTPException) as info:
        require_price_pipeline_operator(current_user=_user("portfolio_management"))
    assert info.value.status_code == 403
    assert info.value.detail == INSTALLATION_OPERATOR_REQUIRED_DETAIL


def test_price_routes_use_the_combined_guard():
    from fastapi.routing import APIRoute
    from main import app

    def names(route):
        found = set()

        def walk(dependant):
            for dep in dependant.dependencies:
                found.add(getattr(dep.call, "__name__", ""))
                walk(dep)

        walk(route.dependant)
        return found

    seen = {}
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/admin/prices/"):
            seen[route.path] = names(route)
    assert set(seen) == {"/admin/prices/status", "/admin/prices/mapping-gaps", "/admin/prices/refresh"}
    for path, guards in seen.items():
        assert {"require_price_pipeline_operator", "require_product_data_manager"} <= guards, path
