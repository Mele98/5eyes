"""S14-02 (Codex H-287, 17.12.2026): keine eingesetzten Firmen- oder
Mandatswerte im Kostenausweis.

Befund 1: ``PUT /tenants/me {"vat_liable": true}`` schrieb fuer eine Schweizer
Firma ohne erfassten Satz 810 Basispunkte -- eine Produktkonstante als
Steuersatz der Firma. Jetzt: 422 ``VAT_RATE_REQUIRED``, nichts gespeichert.

Befund 2: ``services/cost_disclosure.py`` setzte bei fehlender
Mandatswaehrung still "CHF" ein. Jetzt: typisierter Block
``COST_DISCLOSURE_CURRENCY_MISSING``, kein Kostenausweis.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import models.tenant as tenant_model
from core.reason_codes import DomainError, ReasonCode
from models.review import AuditLog
from models.tenant import Tenant
from routers import tenants
from services import cost_disclosure
from services.cost_disclosure import (
    build_cost_disclosure,
    build_cost_disclosure_for_run,
    tenant_vat_setting,
)
from tests.monolith_source import FRONTEND_DIR
from tests.test_k25c_vat_cost_disclosure import api  # noqa: F401  (Fixture)


# ----------------------------------------------------------- MWST-Satz ----


def _vat_audits(factory) -> int:
    with factory() as s:
        return s.query(AuditLog).filter(AuditLog.field_name == "tenant.vat").count()


def test_first_activation_without_rate_is_a_typed_422_and_stores_nothing(api):
    client, factory, _user = api
    resp = client.put("/tenants/me", json={"vat_liable": True})
    assert resp.status_code == 422, resp.text  # ohne Fix: 200 mit vat_rate_bps 810
    detail = resp.json()["detail"]
    assert detail["reason_code"] == "VAT_RATE_REQUIRED" and detail["field"] == "vat_rate_bps"
    assert "Ares setzt keinen Satz ein" in detail["message"]
    with factory() as s:
        row = s.get(Tenant, "main")
        assert (row.vat_liable, row.vat_rate_bps) == (0, None)
        assert tenant_vat_setting(s, "main") is None
    assert _vat_audits(factory) == 0


def test_no_built_in_rate_exists_for_any_country():
    assert not [name for name in vars(tenant_model) if name.startswith("VAT_DEFAULT")]
    assert not [name for name in vars(tenants) if name.startswith("VAT_DEFAULT")]
    for land in ("CH", "ch", "DE", "LI", "", None):
        firm = SimpleNamespace(vat_liable=0, vat_rate_bps=None, home_jurisdiction=land, id="fixture")
        with patch.object(tenants, "log") as audit, pytest.raises(HTTPException) as err:
            tenants._apply_vat_setting(None, SimpleNamespace(id="u", full_name="U"), firm, None,
                                       {"vat_liable": True})
        assert err.value.status_code == 422
        assert (firm.vat_liable, firm.vat_rate_bps) == (0, None)
        audit.assert_not_called()


def test_explicit_rate_is_stored_unchanged_and_survives_unrelated_changes(api):
    client, factory, _user = api
    ok = client.put("/tenants/me", json={"vat_liable": True, "vat_rate_bps": 123})  # synthetisch
    assert ok.status_code == 200 and (ok.json()["vat_liable"], ok.json()["vat_rate_bps"]) == (1, 123)
    # sachfremde Aenderung: Satz bleibt, kein weiterer MWST-Protokolleintrag
    other = client.put("/tenants/me", json={"display_name": "Firma neu"})
    assert other.status_code == 200, other.text
    assert (other.json()["vat_liable"], other.json()["vat_rate_bps"]) == (1, 123)
    # erneutes Bestaetigen der Pflicht ohne Satz: der erfasste Satz gilt weiter
    again = client.put("/tenants/me", json={"vat_liable": True})
    assert again.status_code == 200 and again.json()["vat_rate_bps"] == 123
    assert _vat_audits(factory) == 1


def test_reactivation_after_switching_off_needs_the_rate_again(api):
    client, factory, _user = api
    assert client.put("/tenants/me", json={"vat_liable": True, "vat_rate_bps": 123}).status_code == 200
    off = client.put("/tenants/me", json={"vat_liable": False})
    assert (off.json()["vat_liable"], off.json()["vat_rate_bps"]) == (0, None)
    assert client.put("/tenants/me", json={"vat_liable": True}).status_code == 422
    with factory() as s:
        assert tenant_vat_setting(s, "main") is None


def test_stale_rate_on_a_not_liable_firm_is_never_revived():
    """Ein Satz in der Spalte einer nicht pflichtigen Firma (Altbestand, Import)
    ist keine bestaetigte Eingabe."""
    firm = SimpleNamespace(vat_liable=0, vat_rate_bps=777, home_jurisdiction="CH", id="fixture")
    with patch.object(tenants, "log"), pytest.raises(HTTPException) as err:
        tenants._apply_vat_setting(None, SimpleNamespace(id="u", full_name="U"), firm, None, {"vat_liable": True})
    assert err.value.status_code == 422 and firm.vat_liable == 0


def _vat_save_body(on: bool, raw) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node nicht vorhanden")
    source = (FRONTEND_DIR / "admin-house-policy.js").read_text(encoding="utf-8")
    script = (
        "var window={};var document={readyState:'loading',addEventListener:function(){},"
        "getElementById:function(){return null;}};\n" + source +
        "\nconsole.log(JSON.stringify(window.adminVatSaveBody(" + json.dumps(on) + "," + json.dumps(raw) + ")));"
    )
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_editor_never_sends_an_activation_without_an_entered_rate():
    assert "MWST-Satz fehlt" in _vat_save_body(True, "")["error"]
    assert "MWST-Satz fehlt" in _vat_save_body(True, "   ")["error"]
    assert "error" in _vat_save_body(True, "8.1") and "error" in _vat_save_body(True, "0")
    assert _vat_save_body(True, " 123 ") == {"body": {"vat_liable": True, "vat_rate_bps": 123}}
    assert _vat_save_body(False, "123") == {"body": {"vat_liable": False}}
    source = (FRONTEND_DIR / "admin-house-policy.js").read_text(encoding="utf-8")
    assert "Normalsatz" not in source and "(810)" not in source


# ------------------------------------------------------ Mandatswaehrung ----


def mandate_currency(*args):
    # spaet aufgeloest: gegen den Stand ohne Fix laufen die uebrigen Tests trotzdem
    return cost_disclosure.mandate_currency(*args)


@pytest.mark.parametrize("value", [None, "", "   ", "CH", "CHFX", "12A", 756, "C F", "ÄÖÜ"])
def test_missing_or_malformed_mandate_currency_is_a_typed_block(value):
    with pytest.raises(DomainError) as err:
        mandate_currency(SimpleNamespace(id="m", base_currency=value))
    assert err.value.reason_code == ReasonCode.COST_DISCLOSURE_CURRENCY_MISSING
    assert err.value.status_code == 409
    assert "keine Währung angenommen" in str(err.value)


def test_mandate_without_the_attribute_is_blocked_too():
    with pytest.raises(DomainError):
        mandate_currency(SimpleNamespace(id="m"))
    with pytest.raises(DomainError):
        mandate_currency(SimpleNamespace(id="m", base_currency="EUR"), "")


def test_known_currency_is_normalised_and_explicit_wins():
    assert mandate_currency(SimpleNamespace(base_currency=" eur ")) == "EUR"
    assert mandate_currency(SimpleNamespace(base_currency="CHF")) == "CHF"
    assert mandate_currency(SimpleNamespace(base_currency=None), "usd") == "USD"


def test_both_builders_block_before_any_read_when_the_currency_is_missing():
    """Ohne Fix: Zeile 298 bzw. 446 setzten "CHF" ein und rechneten weiter."""
    class NoDb:
        def __getattr__(self, name):
            raise AssertionError(f"Datenbankzugriff vor der Waehrungspruefung: {name}")

    mandate = SimpleNamespace(id="m-ohne", tenant_id="main", base_currency=None)
    for call in (
        lambda: build_cost_disclosure(NoDb(), mandate),
        lambda: build_cost_disclosure(NoDb(), mandate, target_allocation_id=None),
        lambda: build_cost_disclosure_for_run(NoDb(), mandate, SimpleNamespace(id="r")),
    ):
        with pytest.raises(DomainError) as err:
            call()
        assert err.value.reason_code == ReasonCode.COST_DISCLOSURE_CURRENCY_MISSING


def test_no_chf_fallback_is_left_on_the_mandate_path():
    source = (cost_disclosure.__file__ and open(cost_disclosure.__file__, encoding="utf-8").read())
    assert 'getattr(mandate, "base_currency", None) or "CHF"' not in source
    assert source.count("currency = mandate_currency(mandate") == 2
