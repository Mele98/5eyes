"""Codex H-297b F1/F2 (zu H-291 3.1): wesentlich geaenderte, noch nicht erneut
freigegebene Produktdaten erscheinen in KEINER kundenwirksamen Ausgabe.

Vorher sperrte ``PRODUCT_DATA_REAPPROVAL_REQUIRED`` nur das zentrale Gate
(Advisory-PDF, Signatur, Handoff, Publikation). Anlagestrategie, Asset
Allocation, Anlagerezept, Protokoll und Kostenausweis renderten die nicht
freigegebenen Daten (live aus ``products``) als finales Kundendokument, der
React-Bericht und das Kundenportal zeigten sie an, und ``_archive_final``
legte sie als neue finale Archivfassung ab.

Jetzt: EIN Vorgate (``assert_client_output_product_release``) vor jedem
Rendern/Archivieren. Der statische Teil prueft ueber die echte
Routentabelle: jede kundenwirksame Route (REPORT_ROUTE_CLASSIFICATION) ruft
das Vorgate, Ausnahmen nur mit Begruendung. Alle Werte sind fiktive Testwerte.
"""
from __future__ import annotations

import ast
import inspect
import textwrap

import pytest
from fastapi import HTTPException

from core.reason_codes import DomainError, ReasonCode
from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401
from tests.test_ccx_p4_allocation_publish import _mandate, _published
from tests.test_finalize_mandate_lock import _FakeRequest
from tests.test_h12_ccx_hygiene import _user
from tests.test_h291_product_data_reapproval import _change_product_of_run

CODE = ReasonCode.PRODUCT_DATA_REAPPROVAL_REQUIRED.value
PRE_GATES = frozenset({"_assert_client_pdf_product_data", "assert_client_output_product_release"})
# Huellen, die das Vorgate nachweislich rufen (test_portal_and_react_report_gate_before_rendering).
PRE_GATE_WRAPPERS = frozenset({"_assert_portal_report_releasable"})

# Kundenwirksame Routen OHNE Produktdaten der Empfehlung. Jede Ausnahme braucht
# eine Begruendung; eine neue kundenwirksame Route ohne Vorgate und ohne
# Eintrag hier macht den Test rot.
EXEMPT_CLIENT_ROUTES: dict[str, str] = {
    "GET /mandates/{mandate_id}/reports/risikoprofil.pdf": (
        "Risikoprofil zur Unterschrift: allokationsfrei (_archive_final_unbound), zeigt keine Produkte"),
    "GET /mandates/{mandate_id}/reports/vertrag.pdf": (
        "Vertragsdokument aus der freigegebenen Vertragsvorlage: allokationsfrei, keine Produktdaten"),
    "GET /mandates/{mandate_id}/reports/backtest.pdf": (
        "Backtest auf den Anlageklassen-Gewichten der Soll-Allokation, liest keine Produktdaten"),
}

def _calls(func) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = node.func
            names.add(target.id if isinstance(target, ast.Name) else getattr(target, "attr", ""))
    return names


def _client_facing_endpoints():
    from main import app
    from services.recommendation_release_gate import REPORT_CLIENT_FACING, REPORT_ROUTE_CLASSIFICATION

    endpoints = {}
    for route in app.routes:
        for method in sorted(getattr(route, "methods", None) or ()):
            endpoints[f"{method} {getattr(route, 'path', '')}"] = getattr(route, "endpoint", None)
    wanted = {key for key, (kind, _why) in REPORT_ROUTE_CLASSIFICATION.items() if kind == REPORT_CLIENT_FACING}
    missing = sorted(wanted - set(endpoints))
    assert not missing, f"klassifizierte kundenwirksame Routen fehlen in der App: {missing}"
    return {key: endpoints[key] for key in sorted(wanted)}


# ------------------------------------------------------------ statischer Waechter
def test_every_client_facing_route_calls_the_product_pre_gate():
    ungated, needless = [], []
    for key, endpoint in _client_facing_endpoints().items():
        gated = bool(_calls(endpoint) & (PRE_GATES | PRE_GATE_WRAPPERS))
        if key in EXEMPT_CLIENT_ROUTES:
            assert EXEMPT_CLIENT_ROUTES[key].strip(), key
            if gated:
                needless.append(key)
        elif not gated:
            ungated.append(key)
    assert not ungated, f"kundenwirksame Routen ohne Produktfreigabe-Vorgate: {ungated}"
    assert not needless, f"Ausnahme ohne Grund (Route ruft das Vorgate): {needless}"


def test_portal_and_react_report_gate_before_rendering():
    import routers.allocation as allocation
    import routers.client_portal as portal

    for wrapper in PRE_GATE_WRAPPERS:
        assert _calls(getattr(portal, wrapper)) & PRE_GATES, wrapper
    assert "assert_client_output_product_release" in _calls(allocation.get_advisory_report)


def test_pre_gate_uses_the_single_product_release_logic():
    import services.recommendation_release_gate as gate

    assert "_assert_product_data_release" in _calls(gate.assert_client_output_product_release)
    assert "_assert_product_data_release" in _calls(gate.assert_recommendation_release_eligible)


# --------------------------------------------------------------- Verhalten
def _locked(session_factory, suffix):
    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, suffix)
    pid, changes = _change_product_of_run(session_factory, run_id, advisor_id, currency="EUR")
    assert changes == ["currency"]
    return advisor_id, mid, pid


def _route_calls():
    import routers.pdf_reports as pdf

    return {
        "contract-signoff.pdf": lambda mid, db, u: pdf.get_contract_signoff_pdf(mandate_id=mid, db=db, current_user=u),
        "depotcheck.pdf": lambda mid, db, u: pdf.get_depotcheck_pdf(
            mandate_id=mid, request=_FakeRequest(), analysis_snapshot_id=None, db=db, current_user=u),
    }


@pytest.mark.parametrize("route", list(_route_calls()))
def test_further_client_pdfs_refuse_unapproved_product_data(session_factory, route):
    advisor_id, mid, pid = _locked(session_factory, f"h297b-{route[:8]}")
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            _route_calls()[route](mid, db, _user(db, advisor_id))
    assert exc.value.reason_code == CODE and exc.value.extra["product_ids"] == [pid], exc.value.as_detail()


def test_react_advisory_report_refuses_unapproved_product_data(session_factory):
    import routers.allocation as allocation

    advisor_id, mid, pid = _locked(session_factory, "h297b-react")
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            allocation.get_advisory_report(mid, db=db, current_user=_user(db, advisor_id))
    assert exc.value.reason_code == CODE and exc.value.extra["product_ids"] == [pid]


def test_client_portal_refuses_unapproved_product_data_neutrally(session_factory):
    import routers.client_portal as portal
    from models.clients import Client
    from models.review import AuditLog

    advisor_id, mid, _pid = _locked(session_factory, "h297b-portal")
    with session_factory() as db:
        mandate = _mandate(db, mid)
        client = db.get(Client, mandate.client_id)
        with pytest.raises(HTTPException) as exc:
            portal._assert_portal_report_releasable(db, mandate, client, _user(db, advisor_id))
        assert exc.value.status_code == 409 and CODE not in str(exc.value.detail)
    with session_factory() as db:
        codes = [row.new_value for row in db.query(AuditLog).filter_by(
            record_id=mid, field_name="client_portal_report_blocked").all()]
    assert codes == [CODE], codes
