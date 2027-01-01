"""H-212 (C-H212-956-01..05): direkte Rolle x Endpunkt-Matrix gegen die API.

Jede Rolle ruft jeden Endpunkt der Tabelle ``ROLE-WORKSPACES`` direkt auf
(nicht ueber die Oberflaeche). Erwartung je Fall:

- Bereich fuer die Rolle sichtbar -> Server laesst die Rolle durch;
- sonst nur durch, wenn der Endpunkt in ``runtime_access`` fuer genau diese
  Rolle erfasst ist (``runtime_read`` = nur GET, ``runtime_write`` begruendet);
- sonst 401/403.
Nie 5xx. Damit sind "UI verborgen" und "legitimer Laufzeitleser" getrennt
modelliert (C-H212-956-05), statt pauschal vermischt.

Fixtures (synthetische Firmen/Konten, Wegwerf-DB) aus test_h180_role_rights_matrix.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

pytest_plugins = ("tests.test_h180_role_rights_matrix",)

from tests.test_h180_role_rights_matrix import _headers  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ROLE_KEYS = {
    "admin": "admin", "advisor": "advisor", "readonly": "readonly",
    "portfolio_management": "pm", "compliance_reviewer": "reviewer", "super_admin": "super_admin",
}


def _table() -> dict:
    source = (ROOT / "ares-desktop" / "frontend" / "role-workspaces.js").read_text(encoding="utf-8")
    block = source.split("/* ROLE-WORKSPACES-BEGIN */", 1)[1].split("/* ROLE-WORKSPACES-END */", 1)[0]
    return json.loads(block[block.index("{"):block.rindex("}") + 1])


def _concrete(path: str) -> str:
    return re.sub(r"\{([^}]+)\}", lambda m: "CH" if m.group(1) == "code" else "missing", path)


def _call(client, role_key: str, endpoint: str):
    method, path = endpoint.split(" ", 1)
    kwargs = {"headers": _headers(role_key)}
    if method not in {"GET", "HEAD", "OPTIONS"}:
        kwargs["json"] = {}
    return client.request(method, _concrete(path), **kwargs)


def _auth_denied(response) -> bool:
    if response.status_code == 401:
        return True
    if response.status_code != 403:
        return False
    try:
        detail = response.json().get("detail")
    except (AttributeError, ValueError):
        return True
    # CH nutzt die datenbasierte CMA-Pipeline bewusst nicht: fachliche 403 nach bestandener Rollenpruefung
    return not (isinstance(detail, str) and detail.startswith("CH nutzt die Kapitalmarktdaten-Pipeline nicht"))


def _cases():
    table = _table()
    runtime = table.get("runtime_access", {})
    for section, entry in table["admin_sections"].items():
        for endpoint in entry["endpoints"]:
            for ui_role, role_key in ROLE_KEYS.items():
                allowed = ui_role in entry["roles"] or ui_role in runtime.get(endpoint, {}).get("roles", [])
                yield pytest.param(section, endpoint, ui_role, role_key, allowed,
                                   id=f"{section}|{endpoint}|{ui_role}")


def test_runtime_access_is_explicit_and_read_only_unless_justified():
    runtime = _table()["runtime_access"]
    assert runtime, "runtime_access fehlt"
    for endpoint, spec in runtime.items():
        assert spec["kind"] in {"runtime_read", "runtime_write"}, endpoint
        assert len(spec["reason"]) >= 20, endpoint
        if spec["kind"] == "runtime_read":
            assert endpoint.startswith("GET "), endpoint
        assert "super_admin" not in spec["roles"], endpoint  # Plattformrolle nie Laufzeitleser von Firmendaten
        assert "portfolio_management" not in spec["roles"] or endpoint.startswith("GET "), endpoint


@pytest.mark.parametrize("section,endpoint,ui_role,role_key,allowed", list(_cases()))
def test_direct_http_matches_workspace_and_runtime_access(client, section, endpoint, ui_role, role_key, allowed):
    response = _call(client, role_key, endpoint)
    assert response.status_code < 500, f"{section} / {endpoint} / {ui_role}: {response.status_code} {response.text[:240]}"
    denied = _auth_denied(response)
    if allowed:
        assert not denied, f"{endpoint} fuer {ui_role} erwartet erlaubt, Server: {response.status_code} {response.text[:200]}"
    else:
        assert denied, f"{endpoint} fuer {ui_role} erwartet gesperrt, Server: {response.status_code} {response.text[:200]}"


def test_platform_role_keeps_its_own_workspace(client):
    assert _call(client, "super_admin", "GET /admin/system/shadow-comparison-aggregate").status_code not in {401, 403}
    for endpoint in ("GET /admin/system/compliance", "GET /admin/system/backups", "GET /admin/system/paths",
                     "GET /admin/system/audit-log", "POST /admin/prices/refresh"):
        assert _call(client, "super_admin", endpoint).status_code in {401, 403}, endpoint


def test_portfolio_management_runs_no_global_backfill(client):
    for endpoint in ("POST /admin/system/annual-returns/backfill", "POST /admin/system/asset-class-prices/backfill"):
        assert _call(client, "pm", endpoint).status_code in {401, 403}, endpoint
        assert _call(client, "admin", endpoint).status_code not in {401, 403}, endpoint  # Einzelfirmenbetrieb


def test_product_evidence_overview_answers_without_server_error(client):
    assert _call(client, "admin", "GET /products/evidence/overview").status_code == 200
    assert _call(client, "pm", "GET /products/evidence/overview").status_code == 200  # H285-11
    for role_key in ("advisor", "readonly", "reviewer", "super_admin"):
        assert _call(client, role_key, "GET /products/evidence/overview").status_code in {401, 403}, role_key
