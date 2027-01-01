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
das Vorgate, Ausnahmen nur mit Begruendung; jede finale Archivablage laeuft
ueber eine gepruefte Funktion (F2). Alle Werte sind fiktive Testwerte.
"""
from __future__ import annotations

import ast
import hashlib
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
# F2: jede Funktion, die ein PDF als Archivfassung ablegt (archive_generated_pdf).
ARCHIVE_WRITERS: dict[str, str] = {
    "_archive_final": "gated",  # ruft das Vorgate selbst (Defense in Depth)
    "_archive_final_unbound": "Risikoprofil ohne Allokationsbindung, keine Produkte (Bindung unzulaessig)",
    "get_vertrag_pdf": "Vertragsdokument ohne Produktdaten (Vertragsvorlage)",
    "get_kundeninformation_pdf": "Kundeninformation Art. 8/9 FIDLEG, intern klassifiziert, keine Empfehlung",
    # pk69h (A1182e P3-4): EIN Archivpfad (409 bei unterschriebenem, geaendertem
    # Inhalt); selbst kein Aufrufer mit eigener Fassung -- seine Aufrufer stehen
    # oben und werden wie direkte Schreiber geprueft.
    "_archive_or_409": "Archivpfad-Wrapper um archive_generated_pdf, Aufrufer oben gelistet",
}
ARCHIVE_PRIMITIVES = frozenset({"archive_generated_pdf", "_archive_or_409"})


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


def test_every_archive_writer_is_gated_or_justified():
    import pkgutil

    import routers

    writers = {}
    for module_info in pkgutil.iter_modules(routers.__path__):
        module = __import__(f"routers.{module_info.name}", fromlist=["_"])
        for name, func in inspect.getmembers(module, inspect.isfunction):
            if func.__module__ == module.__name__ and _calls(func) & ARCHIVE_PRIMITIVES:
                writers[name] = func
    assert set(writers) == set(ARCHIVE_WRITERS), sorted(writers)
    for name, func in writers.items():
        assert ARCHIVE_WRITERS[name].strip(), name
        if ARCHIVE_WRITERS[name] == "gated":
            assert _calls(func) & PRE_GATES, f"{name} legt finale Fassungen ohne Produktfreigabe-Vorgate ab"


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


def test_final_archive_refuses_a_version_with_unapproved_product_data(session_factory):
    """F2: auch wenn ein Aufrufer das Vorgate vor dem Rendern verpasst, legt
    ``_archive_final`` keine neue finale (signierbare) Fassung ab."""
    import routers.pdf_reports as pdf
    from models.review import ContractDocument

    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, "h297b-archive")

    def versions():
        with session_factory() as db:
            return db.query(ContractDocument).filter_by(mandate_id=mid, document_type="Anlagerezept").count()

    with session_factory() as db:
        pdf.get_portfolio_pdf(mandate_id=mid, request=_FakeRequest(), db=db, current_user=_user(db, advisor_id))
    before = versions()
    assert before == 1
    _change_product_of_run(session_factory, run_id, advisor_id, currency="EUR")
    with session_factory() as db:
        mandate, user = _mandate(db, mid), _user(db, advisor_id)
        ctx = pdf._build_pdf_context(mandate, user, db, document="Portfolio")
        assert pdf._ctx_mode(ctx) == "none"
        with pytest.raises(DomainError) as exc:
            pdf._archive_final(
                ctx, db, mandate_id=mid, document_type="Anlagerezept", title="Portfolio-/Umsetzungsplan",
                pdf_bytes=b"%PDF-1.4 H297B", content_hash=hashlib.sha256(b"h297b-unapproved").hexdigest(), current_user=user,
                ip_address=None, binding=pdf._document_binding(db, mandate),
            )
    assert exc.value.reason_code == CODE, exc.value.as_detail()
    assert versions() == before
