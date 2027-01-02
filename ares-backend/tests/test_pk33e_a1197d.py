"""PK-33e (A1197d, H-392): Gebuehrenvereinbarung -- eine Sperre an der Quelle.

* P1-1: abgelaufen (bzw. keine Fassung gilt) und keine Firmenvorgabe -> JEDER
  neue Lauf (Generate Soll-Allokation und Empfehlung, manuelle Soll-Allokation,
  manueller Lauf) 409 ``MFA_ENDED_NO_DEFAULT``, bevor etwas geschrieben wird;
  kein Kanal liefert danach 200 mit einer Gebuehrenaussage. Die Meldung nennt
  nur «Firmenvorgabe erfassen», nie «neu berechnen».
* P2-1: MWST-Konflikt -- dieselbe Regel; im Kundentext kein Konfigurationsgrund.
* P2-2: kein Kunden-PDF (alle Typen, Zustaende s1-s4) traegt eine Anweisung an
  den Berater.
* P3: Cache-Digest, Zuercher Tag, Maske, Reporting/Portal, xfail-Nachdruck,
  Testfaelle zu den ueberlebenden Mutanten A1/A2/A4/A5/A6/A8/A9/A11.

Echte DB-Zeilen in einer Temp-DB je Test, Uhr eingefroren (time_machine).
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import unicodedata
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
import time_machine
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import core.customer_terms as ct
import core.fee_agreement as fa
from tests.pk33_support import add_agreement, add_client_signed_contract

STAFFEL = lambda top: json.dumps({"management_fee_bps": None, "not_applicable": [  # noqa: E731
    "default_advisory_fee_bps", "custody_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"],
    "schedule": {"applies_to": "management_fee_bps", "currency": "CHF", "mode": "marginal",
                 "tiers": [[100_000_000, 100], [None, top]], "minimum_fee_rappen": 500_000, "flat_fee_rappen": None}})
DEFAULT = json.dumps({"management_fee_bps": 100, "not_applicable": [
    "default_advisory_fee_bps", "custody_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]})
DEFAULT_WITH_GAP = json.dumps({"management_fee_bps": 100, "not_applicable": ["default_advisory_fee_bps"]})
QS = ("start_year=2018&end_year=2021&resolution=annual&benchmark_equities_bps=5000&benchmark_bonds_bps=5000"
      "&benchmark_real_estate_bps=0&benchmark_alternatives_bps=0&benchmark_liquidity_bps=0")
NO_DEFAULT = "MFA_ENDED_NO_DEFAULT"
# Kanaele mit einer Gebuehrenaussage (Auftrag: 14 Kanaele) -- GET ausser den Laeufen.
CHANNELS = [
    ("prognose", "/mandates/{m}/target-allocation/current/payload"),
    ("anlagestrategie.pdf", "/mandates/{m}/reports/anlagestrategie.pdf"),
    ("assetallocation.pdf", "/mandates/{m}/reports/assetallocation.pdf"),
    ("beratung.json", "/mandates/{m}/advisory-report"),
    ("beratung.pdf", "/mandates/{m}/reports/advisory-report.pdf"),
    ("depotcheck", "/mandates/{m}/depot-check"),
    ("depotcheck.pdf", "/mandates/{m}/reports/depotcheck.pdf"),
    ("portfolio.pdf", "/mandates/{m}/reports/portfolio.pdf"),
    ("kosten", "/mandates/{m}/cost-disclosure/ex-ante"),
    ("kosten.pdf", "/mandates/{m}/reports/cost-disclosure.pdf"),
    ("backtest", "/mandates/{m}/backtest/strategy?" + QS),
    ("backtest.pdf", "/mandates/{m}/reports/backtest.pdf"),
    ("signoff.pdf", "/mandates/{m}/reports/contract-signoff.pdf"),
    ("vertrag.pdf", "/mandates/{m}/reports/vertrag.pdf"),
]
# Aussagen ueber die Herkunft bzw. Hoehe der Gebuehren (ohne Vorgabe nie mit 200).
FEE_CLAIM = re.compile(r"gemäss Firmenvorgabe|gilt die Firmenvorgabe|mit der Firmenvorgabe|gemäss Vereinbarung"
                       r"|gemäss Gebührenvereinbarung|gemäss erfasstem Gebührenmodell|Vermögensverwaltungsgebühr")
# Alle Kunden-PDF-Typen (routers/pdf_reports.py); Vertrag zuletzt (der Abruf archiviert).
CUSTOMER_PDFS = [
    ("kostenausweis", "/mandates/{m}/reports/cost-disclosure.pdf"),
    ("backtest", "/mandates/{m}/reports/backtest.pdf"),
    ("anlagestrategie", "/mandates/{m}/reports/anlagestrategie.pdf"),
    ("assetallocation", "/mandates/{m}/reports/assetallocation.pdf"),
    ("beratung", "/mandates/{m}/reports/advisory-report.pdf"),
    ("depotcheck", "/mandates/{m}/reports/depotcheck.pdf"),
    ("portfolio", "/mandates/{m}/reports/portfolio.pdf"),
    ("signoff", "/mandates/{m}/reports/contract-signoff.pdf"),
    ("kundeninformation", "/mandates/{m}/reports/kundeninformation.pdf"),
    ("protokoll", "/mandates/{m}/reports/protokoll.pdf"),
    ("risikoprofil", "/mandates/{m}/reports/risikoprofil.pdf"),
    ("vertrag", "/mandates/{m}/reports/vertrag.pdf"),
]
# Anweisungen an den Berater (Auftrag P2-2): auch mit Datum im Satz, getrennt
# ueber Zeilen, mit weichem Trennzeichen oder Umschrift.
INSTRUCTION = re.compile(r"neu\s+berechnen|pr(?:ü|ue)fen\s+und|\bbitte\b|\berfassen\b|berechnen\s+Sie"
                         # Nachtrag (CTO): Imperativ-Infinitiv am Satzende
                         r"|\b(?:informieren|dokumentieren|pr(?:ü|ue)fen|erfassen|nachholen)\s*[.!](?![.\s]*\.)",
                         re.IGNORECASE)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """Stiftungs-Beispielfall (vollstaendiges Mandat) in einer Temp-DB; Firma
    MWST-pflichtig 8.1 %; Uhr 02.01.2027 09:00 UTC."""
    from database import Base, get_db
    from main import app
    from models.mandates import Mandate
    from models.tenant import DEFAULT_TENANT_ID, Tenant
    from models.users import User
    from services.auth import get_current_user
    from services.foundation_example import FOUNDATION_MANDATE_NUMBER, upsert_foundation_example_case
    from tests.risk_fixture_helpers import noop_lifespan
    from tests.test_backtest_projection_gate import _seed_annual_returns
    import database as _database

    traveller = time_machine.travel("2027-01-02T09:00:00Z", tick=False)
    traveller.start()
    engine = create_engine(f"sqlite:///{tmp_path / 'pk33e.db'}", connect_args={"check_same_thread": False})
    for url in (str(engine.url), str(_database.engine.url)):  # PFLICHT: nie eine Live-DB
        low = url.replace("\\", "/").lower()
        assert all(bad not in low for bad in ("/ares/", "/ares.db", "/5eyes/", "c:/arestest", "/tmp/tester")), low
    Base.metadata.create_all(bind=engine)
    sf = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    _seed_annual_returns(sf)
    now = "2026-12-01T00:00:00.000Z"
    with sf() as s:
        for uid in ("pk33e-admin", "pk33-advisor", "pk33-admin"):
            s.add(User(id=uid, username=uid, password_hash="h", full_name=uid, role="admin", is_active=1,
                       created_at=now, updated_at=now))
        s.commit()
        upsert_foundation_example_case(s, s.get(User, "pk33e-admin"))
        s.commit()
        m = s.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one()
        m.tenant_id = m.tenant_id or DEFAULT_TENANT_ID
        tenant = s.get(Tenant, m.tenant_id)
        if tenant is None:
            tenant = Tenant(id=m.tenant_id, display_name="Testhaus", slug="testhaus", created_at=now, updated_at=now)
            s.add(tenant)
        tenant.vat_liable, tenant.vat_rate_bps = 1, 810
        s.commit()
        mid = m.id
        admin = s.get(User, "pk33e-admin")
        s.expunge(admin)

    def _db():
        with sf() as s:
            yield s

    monkeypatch.setattr(app.router, "lifespan_context", noop_lifespan)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: admin
    try:
        with TestClient(app) as client:
            yield SimpleNamespace(client=client, sf=sf, mid=mid, engine=engine)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        traveller.stop()


def _firm_default(w, value):
    from models.allocation import OptimizerPolicy
    with w.sf() as s:
        for policy in s.query(OptimizerPolicy).all():
            policy.fee_model_json = value
        s.commit()


def _invalidate(w):
    from services import advisory_report_cache
    advisory_report_cache.invalidate_mandate(w.mid)


def _regen(w, *, ok=True):
    r1 = w.client.post(f"/mandates/{w.mid}/target-allocation/generate", json={})
    r2 = w.client.post(f"/mandates/{w.mid}/recommendations/generate", json={})
    if ok:
        assert (r1.status_code, r2.status_code) == (200, 200), (r1.text[:300], r2.text[:300])
    return r1, r2


def _detail(response) -> dict:
    try:
        detail = response.json().get("detail")
    except ValueError:
        return {}
    return detail if isinstance(detail, dict) else {"message": str(detail)}


def _normalized(value: str) -> str:
    """Textvergleich wie der Leser: Entities, weiche Trennzeichen, Silbentrennung
    am Zeilenende und Zeilenumbrueche aufgeloest."""
    out = unicodedata.normalize("NFKC", str(value or "")).replace("\u00ad", "")
    out = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", out)
    return re.sub(r"\s+", " ", out)


def _pdf_text(content: bytes) -> str:
    import pypdf
    return _normalized("\n".join(p.extract_text() or "" for p in pypdf.PdfReader(io.BytesIO(content)).pages))


def _body(response) -> str:
    if "pdf" in response.headers.get("content-type", ""):
        return _pdf_text(response.content)
    return _normalized(response.text)


def _rows(w, table) -> int:
    with w.engine.connect() as c:
        return int(c.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar())


def _current_ta(w):
    from models.allocation import TargetAllocation
    with w.sf() as s:
        return s.query(TargetAllocation).filter(TargetAllocation.mandate_id == w.mid,
                                                TargetAllocation.is_current == 1,
                                                TargetAllocation.deleted_at.is_(None)).one()


def _expired_world(w, *, default=DEFAULT):
    """Fassung 1 gilt vom 01.01.2026 bis 02.01.2027; Lauf am 02.01.2027 (mit Vorgabe)."""
    _firm_default(w, DEFAULT)
    with w.sf() as s:
        add_agreement(s, w.mid, STAFFEL(80), valid_from="2026-01-01", valid_until="2027-01-02")
        s.commit()
    _regen(w)
    if default != DEFAULT:
        _firm_default(w, default)


def _manual_ta_body(w) -> dict:
    ta = _current_ta(w)
    keys = [c for c in ("target_equities_bps", "target_bonds_bps", "target_real_estate_bps",
                        "target_alternatives_bps", "target_liquidity_bps", "band_equities_min_bps",
                        "band_equities_max_bps", "band_bonds_min_bps", "band_bonds_max_bps",
                        "band_real_estate_min_bps", "band_real_estate_max_bps", "band_alternatives_min_bps",
                        "band_alternatives_max_bps", "band_liquidity_min_bps", "band_liquidity_max_bps")]
    body = {k: int(getattr(ta, k)) for k in keys}
    body.update(policy_id=ta.policy_id, based_on_assessment_id=ta.based_on_assessment_id,
                override_reason="PK-33e: manuelle Soll-Allokation nach Ablauf",
                expected_current_allocation_id=ta.id,
                expected_current_allocation_version=int(getattr(ta, "version", 0) or 0))
    return body


# --- P1-1: die Sperre sitzt an der Quelle jedes neuen Laufs -------------------------------------


def test_p1_1_no_new_run_after_expiry_without_default_and_no_channel_claims_fees(world):
    w = world
    _expired_world(w)
    with time_machine.travel("2027-01-03T09:00:00Z", tick=False):
        _firm_default(w, None)
        ta = _current_ta(w)
        before = {t: _rows(w, t) for t in ("target_allocations", "recommendation_runs")}
        r_ta, r_run = _regen(w, ok=False)
        manual = w.client.post(f"/mandates/{w.mid}/target-allocation", json=_manual_ta_body(w))
        run = w.client.post(f"/mandates/{w.mid}/recommendations", json={
            "run_type": "Review", "target_allocation_id": ta.id, "policy_id": ta.policy_id,
            "fee_assumptions_json": DEFAULT})
        # Verhalten zuerst (G1): jeder neue Lauf 409, nichts geschrieben.
        assert [r.status_code for r in (r_ta, r_run, manual, run)] == [409] * 4, \
            [(r.status_code, r.text[:160]) for r in (r_ta, r_run, manual, run)]
        assert {t: _rows(w, t) for t in before} == before
        # Generate und manuelle Soll-Allokation: die Sperre der Gebuehrenbestimmung selbst.
        for response in (r_ta, manual):
            assert _detail(response).get("reason_code") == NO_DEFAULT, response.text[:400]
        message = ct.fee_agreement_no_default_message({"ended_on": "2027-01-02"})
        for response in (r_ta, manual):
            assert _detail(response)["message"] == message
        # Empfehlungslauf auf der gespeicherten Strategie: dieselbe Sperre (Veraltet-Grund
        # aus derselben Regel), ohne «neu berechnen».
        for response in (r_run, run):
            detail = _detail(response)
            assert response.status_code == 409 and message in detail["message"], response.text[:400]
            assert detail.get("reason_code") in (None, NO_DEFAULT)
        for response in (r_ta, manual, r_run, run):
            assert "neu berechnen" not in _detail(response)["message"]
        assert {t: _rows(w, t) for t in before} == before  # nichts geschrieben
        _invalidate(w)
        for name, path in CHANNELS:
            response = w.client.get(path.format(m=w.mid))
            if response.status_code == 200:
                claim = FEE_CLAIM.search(_body(response))
                assert claim is None, (name, claim and claim.group(0))
            else:
                assert response.status_code == 409, (name, response.status_code, response.text[:300])


def test_p1_1_control_with_default_new_run_carries_the_default_fee(world):
    w = world
    _expired_world(w)
    with time_machine.travel("2027-01-03T09:00:00Z", tick=False):
        _regen(w)
        with w.engine.connect() as c:
            fees, origin = c.execute(text("SELECT fee_assumptions_json, fee_origin_json FROM recommendation_runs "
                                          "ORDER BY created_at DESC, rowid DESC LIMIT 1")).one()
        assert fees == DEFAULT and json.loads(origin)["kind"] == fa.RUN_FEE_SOURCE_POLICY
        _invalidate(w)
        cost = w.client.get(f"/mandates/{w.mid}/cost-disclosure/ex-ante")
        assert cost.status_code == 200, cost.text[:300]
        body = cost.json()
        assert body["fee_origin"] == fa.FEE_ORIGIN_FIRM_POLICY
        assert body["scope_included"].startswith("Enthalten: Gebühren gemäss Firmenvorgabe")
        assert not body.get("fee_agreement_reference")  # der neue Lauf gilt heute (kein Fassungsverweis)
        pdf = _body(w.client.get(f"/mandates/{w.mid}/reports/cost-disclosure.pdf"))
        assert "Vermögensverwaltungsgebühr" in pdf and "1.00 %" in pdf


# --- P2-2: kein Kunden-PDF traegt eine Anweisung an den Berater (alle Typen, s1-s4) --------------


def _three_versions(w):
    """Fassung 1 ab 01.01.2026, Fassung 2 ab 01.01.2027, Fassung 3 ab 01.06.2027; Lauf 02.01.2027."""
    with w.sf() as s:
        v1 = add_agreement(s, w.mid, STAFFEL(80), valid_from="2026-01-01")
        v2 = add_agreement(s, w.mid, STAFFEL(70), valid_from="2027-01-01", supersedes_id=v1.id)
        add_agreement(s, w.mid, STAFFEL(60), valid_from="2027-06-01", supersedes_id=v2.id)
        s.commit()
    _regen(w)


STATES = {
    # s1: Fassung 2 gilt und ist die der Strategie; s2: seit 01.06.2027 gilt Fassung 3
    # (Strategie veraltet); s3: abgelaufen, Firmenvorgabe gilt; s4: abgelaufen, keine
    # Firmenvorgabe (Generate 409, die Kanaele sperren).
    "s1": (_three_versions, None, "2027-01-02T09:00:00Z"),
    "s2": (_three_versions, None, "2027-06-01T09:00:00Z"),
    "s3": (_expired_world, None, "2027-01-03T09:00:00Z"),
    "s4": (_expired_world, "no_default", "2027-01-03T09:00:00Z"),
}


def _save(name: str, content: bytes) -> None:
    """G5: PDFs mit Kopf-SHA im Namen (nur mit ``PK33E_OUT``)."""
    import os
    out = os.environ.get("PK33E_OUT")
    if out:
        os.makedirs(os.path.join(out, "g5"), exist_ok=True)
        with open(os.path.join(out, "g5", f"{os.environ.get('PK33E_SHA', 'head')}_{name}.pdf"), "wb") as fh:
            fh.write(content)


@pytest.mark.parametrize("state", sorted(STATES))
def test_p2_2_no_customer_pdf_carries_an_advisor_instruction(world, state):
    w = world
    setup, variant, when = STATES[state]
    setup(w)
    from tests.test_pk33f_a1197e import ADVISOR_INSTRUCTION, layout_trace, orphan_headings
    rendered, hits, bodies = [], [], {}
    with time_machine.travel(when, tick=False):
        if variant == "no_default":
            _firm_default(w, None)
            r_ta, _r_run = _regen(w, ok=False)
            assert r_ta.status_code == 409 and _detail(r_ta).get("reason_code") == NO_DEFAULT
        _invalidate(w)
        for name, path in CUSTOMER_PDFS:
            with layout_trace() as docs:  # PK-33f: Ueberschriften strukturell (Absatzstil)
                response = w.client.get(path.format(m=w.mid))
            if response.status_code != 200:
                assert response.status_code == 409, (state, name, response.status_code, response.text[:300])
                continue
            assert response.headers["content-type"].startswith("application/pdf"), (state, name)
            _save(f"{state}_{name}", response.content)
            body = _pdf_text(response.content)
            bodies[name] = body
            hits += [(name, body[max(0, h.start() - 120):h.end() + 40]) for h in INSTRUCTION.finditer(body)]
            hits += [(name, body[max(0, h.start() - 120):h.end() + 40]) for h in ADVISOR_INSTRUCTION.finditer(body)]
            hits += [(name, f"Dezimalkomma: {h.group(0)}") for h in re.finditer(r"\d,\d+\s?%", body)]
            hits += [(name, f"Überschrift allein am Seitenende S. {n}: {title}") for n, title in orphan_headings(docs)]
            rendered.append(name)
    assert not hits, "\n".join(f"{state} {name}: …{snippet}…" for name, snippet in hits)
    # PK-33f (A1197e P2-3): Kenntniszeilen summieren sichtbar auf 100.0 %, und eine
    # ganze Anlageklasse zeigt dieselbe Zahl wie der Beratungsbericht.
    shares = re.findall(r"Anlageklasse ([^(]+?) \((\d+\.\d) % der Strategie\)", bodies.get("protokoll", ""))
    if shares and state != "s4":
        assert sum(int(v.replace(".", "")) for _, v in shares) == 1000, shares
        for label, value in shares:
            if " – " not in label and "beratung" in bodies:
                assert f"{label} — {value} %" in bodies["beratung"], (state, label, value)
    # Positivkontrolle: die Dokumente mit der Gebuehrenaussage sind gerendert worden.
    expected = {"s1": {"kostenausweis", "backtest", "anlagestrategie", "beratung"},
                "s2": {"kostenausweis", "backtest", "beratung"},
                "s3": {"kostenausweis", "backtest", "beratung"}, "s4": set()}[state]
    assert expected <= set(rendered), (state, rendered)


@pytest.mark.parametrize("text", [
    "Seit 01.06.2027 gilt Fassung 3. Bitte Strategie ab 02.01.2027 neu berechnen.",
    "Der Lauf ist veraltet; bitte neu berechnen, finalisieren und publizieren.",
    "Bitte Kurse laden.",
    "Risikoprofil prüfen und Strategie neu berechnen.",
    "Strategie neu berechnen (siehe Compliance-Audit, Sektion 19).",
    "Ohne geltende Gebühren weist Ares keine Kosten aus: Firmenvorgabe erfassen.",
    "Sterbetafel aktualisiert (BFS 2025) – Planungshorizont neu berechnen.",
])
def test_p2_2_customer_filter_drops_every_instruction_also_with_a_date(text):
    out = ct.customer_gate_text(text) or ""
    assert INSTRUCTION.search(out) is None, out
    # die Tatsache bleibt (Datum beendet keinen Satz)
    if text.startswith("Seit 01.06.2027"):
        assert out == "Seit 01.06.2027 gilt Fassung 3."
    if text.startswith("Der Lauf"):
        assert out == "Der Lauf ist veraltet."


# --- P2-1: MWST-Konflikt -- dieselbe Regel, im Kundentext kein Konfigurationsgrund -------------


def _vat_conflict_world(w):
    """Fassung «ohne MWST» bei einer MWST-pflichtigen Firma: am Stichtag gilt keine Fassung."""
    _firm_default(w, DEFAULT)
    with w.sf() as s:
        add_agreement(s, w.mid, STAFFEL(80), valid_from="2026-01-01", vat_treatment="no_vat")
        s.commit()


def test_p2_1_vat_conflict_without_default_blocks_like_the_expiry(world):
    w = world
    _vat_conflict_world(w)
    _firm_default(w, None)
    r_ta, _r_run = _regen(w, ok=False)
    detail = _detail(r_ta)
    assert r_ta.status_code == 409 and detail.get("reason_code") == NO_DEFAULT, r_ta.text[:300]
    assert detail["message"] == ct.fee_agreement_no_default_message({"ended_on": None})
    assert "MWST" not in detail["message"] and "neu berechnen" not in detail["message"]


def test_p2_1_vat_conflict_with_default_names_no_configuration_reason(world):
    w = world
    _vat_conflict_world(w)
    _regen(w)
    _invalidate(w)
    cost = w.client.get(f"/mandates/{w.mid}/cost-disclosure/ex-ante")
    assert cost.status_code == 200 and cost.json()["fee_origin"] == fa.FEE_ORIGIN_FIRM_POLICY, cost.text[:300]
    payload = w.client.get(f"/mandates/{w.mid}/target-allocation/current/payload")
    assert payload.status_code == 200, payload.text[:300]
    note = "Die Gebührenvereinbarung des Mandats gilt am Stichtag 02.01.2027 nicht; gerechnet ist mit der Firmenvorgabe."
    prognose = _normalized(payload.text)
    assert note in prognose  # Positivkontrolle: die Tatsache steht da
    channels = {"prognose": prognose, "kosten": _normalized(cost.text)}
    for name in ("cost-disclosure", "anlagestrategie", "assetallocation", "advisory-report"):
        response = w.client.get(f"/mandates/{w.mid}/reports/{name}.pdf")
        if response.status_code == 200:
            channels[name] = _body(response)
    for name, where in channels.items():
        assert "MWST-Einstellung" not in where and "MWST-Behandlung" not in where, (name, where[:400])
    # die Vertragsstelle selbst: «Heute gilt keine Fassung; es gilt die Firmenvorgabe.» ohne Grund
    assert ct.fee_agreement_customer_reason("vat_treatment_conflict") == ""
    assert ct.FEE_AGREEMENT_NOT_APPLICABLE.format(reason="").replace(" ()", "") == \
        "Heute gilt keine Fassung; es gilt die Firmenvorgabe."


# --- P3-1: Cache-Digest deckt Nachweis, Firmen-MWST und Firmenvorgabe ------------------------


def test_p3_1_cache_scope_changes_with_evidence_vat_and_default(world):
    from models.mandates import Mandate
    from models.review import ContractDocument
    from models.tenant import Tenant
    from services.advisory_decision_envelope import advisory_report_cache_scope
    w = world
    _firm_default(w, DEFAULT)
    with w.sf() as s:
        row = add_agreement(s, w.mid, STAFFEL(80), valid_from="2026-01-01")
        s.commit()
        doc_id = row.evidence_document_id
    _regen(w)
    scopes = []

    def scope():
        with w.sf() as s:
            value = advisory_report_cache_scope(s, s.get(Mandate, w.mid))
        scopes.append(value)
        return value

    first = scope()
    assert scope() == first  # ohne Aenderung derselbe Scope
    with w.sf() as s:  # Soft-Delete des unterschriebenen Vertrags: der Nachweis faellt weg
        s.get(ContractDocument, doc_id).deleted_at = "2027-01-02T09:30:00.000Z"
        s.commit()
    after_delete = scope()
    assert after_delete != first
    with w.sf() as s:
        tenant = s.get(Tenant, s.get(Mandate, w.mid).tenant_id)
        tenant.vat_rate_bps = 770
        s.commit()
    after_vat = scope()
    assert after_vat != after_delete
    _firm_default(w, DEFAULT_WITH_GAP)
    assert scope() != after_vat
    assert len(set(scopes)) == len(scopes) - 1


def test_p3_1_cached_report_does_not_outlive_the_deleted_contract(world):
    from models.review import ContractDocument
    w = world
    _firm_default(w, DEFAULT)
    with w.sf() as s:
        row = add_agreement(s, w.mid, STAFFEL(80), valid_from="2026-01-01")
        s.commit()
        doc_id = row.evidence_document_id
    _regen(w)
    _invalidate(w)
    first = w.client.get(f"/mandates/{w.mid}/advisory-report")
    assert first.status_code == 200, first.text[:300]
    assert (first.json().get("cost_disclosure") or {}).get("fee_origin") == fa.FEE_ORIGIN_AGREED_MANDATE
    with w.sf() as s:
        s.get(ContractDocument, doc_id).deleted_at = "2027-01-02T09:30:00.000Z"
        s.commit()
    second = w.client.get(f"/mandates/{w.mid}/advisory-report")  # kein invalidate: nur der Scope
    section = (second.json() or {}).get("cost_disclosure") or {} if second.status_code == 200 else {}
    assert section.get("fee_origin") != fa.FEE_ORIGIN_AGREED_MANDATE, section


# --- P3-2: Zuercher Tag auch auf einem UTC-Host -----------------------------------------------


def test_p3_2_run_binds_the_zurich_day_on_a_utc_host(monkeypatch):
    import services.valuation_clock as vc

    class UtcHostDate(date):
        """``date.today()`` eines Hosts in UTC (Server ohne Zone)."""

        @classmethod
        def today(cls):
            return datetime.now(timezone.utc).date()

    monkeypatch.setattr(vc, "date", UtcHostDate)

    @vc.binds_run_valuation_date
    def run():
        return vc.valuation_date()

    with time_machine.travel("2027-01-02T23:30:00Z", tick=False):
        assert UtcHostDate.today() == date(2027, 1, 2)  # Positivkontrolle: Host-Tag UTC
        assert run() == date(2027, 1, 3)  # Zuerich: schon der 03.01.
    with time_machine.travel("2027-06-01T21:59:00Z", tick=False):
        assert run() == date(2027, 6, 1)  # Sommerzeit: 23:59 in Zuerich
    with time_machine.travel("2027-06-01T22:00:00Z", tick=False):
        assert run() == date(2027, 6, 2)


# --- P3-6: Maske, Reporting und Portal ohne Vorgabe ------------------------------------------


def test_p3_6_mask_without_default_claims_no_default_and_says_it_once(world):
    import services.mandate_fee_agreements as mfa
    from models.mandates import Mandate
    from models.users import User
    w = world
    _expired_world(w)
    with time_machine.travel("2027-01-03T09:00:00Z", tick=False), w.sf() as s:
        _firm_default(w, None)
        out = mfa.list_out(s, s.get(User, "pk33e-admin"), s.get(Mandate, w.mid))
    status = out["status_text"]
    # Verhalten zuerst (G1): keine Firmenvorgabe behauptet, der Ablauf einmal, keine Neuberechnung.
    assert "gilt die Firmenvorgabe" not in status, status
    assert status.count("abgelaufen") == 1 and "neu berechnen" not in status, status
    fact = ct.fee_agreement_no_default_fact({"ended_on": "2027-01-02"})
    assert fact in status and status.count(fact) == 1, status


def test_p3_6_mask_with_default_names_the_expiry_once(world):
    import services.mandate_fee_agreements as mfa
    from models.mandates import Mandate
    from models.users import User
    w = world
    _expired_world(w)
    with time_machine.travel("2027-01-03T09:00:00Z", tick=False), w.sf() as s:
        out = mfa.list_out(s, s.get(User, "pk33e-admin"), s.get(Mandate, w.mid))
    status = out["status_text"]
    assert status.count("abgelaufen") == 1, status
    assert "am 02.01.2027 abgelaufen" in status and "Firmenvorgabe" in status


def test_p3_6_reporting_and_portal_carry_the_reason_code_not_degraded(world):
    from models.mandates import Mandate
    from services.advisory_report import compute_advisory_report
    w = world
    _expired_world(w)
    with time_machine.travel("2027-01-03T09:00:00Z", tick=False):
        _firm_default(w, None)
        _invalidate(w)
        report = w.client.get(f"/mandates/{w.mid}/advisory-report")
        assert report.status_code == 200, report.text[:300]
        section = report.json()["cost_disclosure"]
        assert section["reason_code"] == NO_DEFAULT and section["available"] is False
        assert section["note"] == ct.fee_agreement_no_default_message({"ended_on": "2027-01-02"})
        assert "degraded" not in section["note"]
        _invalidate(w)
        with w.sf() as s:
            portal = compute_advisory_report(s, s.get(Mandate, w.mid), client_facing=True)["cost_disclosure"]
        assert portal["reason_code"] == NO_DEFAULT
        assert portal["note"] == (ct.fee_agreement_no_default_fact({"ended_on": "2027-01-02"})
                                  + " Ohne geltende Gebühren weist Ares keine Kosten aus.")
        assert "degraded" not in portal["note"] and not INSTRUCTION.search(portal["note"])


# --- A1182e: Vertragsnachdruck ueber die echte Route -----------------------------------------


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="#1182: GET vertrag.pdf legt auf #1197 je Abruf eine neue Fassung an, die den "
                          "unterschriebenen Vertrag ersetzt; mit #1182 (Nachdruck ohne neue Fassung) XPASS -- "
                          "dann xfail entfernen (strict: ein XPASS vor der Integration ist ein Fehler)")
def test_fee_evidence_stays_valid_after_three_contract_reprints_via_route(world):
    from models.mandates import Mandate
    from models.review import ContractDocument
    from tests.client_onboarding_fixture import satisfy_client_onboarding
    w = world
    _firm_default(w, DEFAULT)
    with w.sf() as s:
        satisfy_client_onboarding(s, s.get(Mandate, w.mid), actor_id="pk33e-admin")
        row = add_agreement(s, w.mid, STAFFEL(80), valid_from="2026-01-01")
        s.get(ContractDocument, row.evidence_document_id).content_json = json.dumps({"ort_unterzeichnung": "Zürich"})
        s.commit()
        doc_id = row.evidence_document_id
    _regen(w)
    for _ in range(3):  # der Nachdruck des unterschriebenen Vertrags ueber die echte Route
        response = w.client.get(f"/mandates/{w.mid}/reports/vertrag.pdf?document_id={doc_id}")
        if response.status_code != 200 or "X-Ares-Contract-Document-Id" not in response.headers:
            # Vorbedingung (kein AssertionError: sonst waere das xfail ein falscher Grund)
            raise RuntimeError(f"Vertrag nicht final archiviert: {response.status_code} "
                               f"{response.headers.get('X-Ares-Draft-Reasons')} {response.text[:200]}")
    _invalidate(w)
    cost = w.client.get(f"/mandates/{w.mid}/cost-disclosure/ex-ante")
    assert cost.status_code == 200 and cost.json()["fee_origin"] == fa.FEE_ORIGIN_AGREED_MANDATE, cost.text[:300]


# --- Mutantentoeter (H-392: A1/A2/A4/A5/A6/A8/A9/A11) ----------------------------------------


def _rec(rid, valid_from, valid_until=None, *, version=1, supersedes=None, status="approved"):
    return {"id": rid, "version": version, "status": status, "valid_from": valid_from, "valid_until": valid_until,
            "supersedes_id": supersedes}


def test_a1_ended_on_is_the_latest_end_of_all_expired_versions():
    records = [_rec("v1", "2025-01-01", "2025-12-31"), _rec("v2", "2026-01-01", "2026-12-31", version=2),
               _rec("v0", "2024-01-01", "2024-06-30", version=3, status="rejected")]
    assert fa.fee_agreement_ended_on(records, "2027-01-02", fa.MANDATE_AGREEMENT_EXPIRED) == "2026-12-31"
    assert fa.fee_agreement_ended_on(records, "2027-01-02", "vat_treatment_conflict") is None
    assert fa.fee_agreement_ended_on(records, "2026-06-01", fa.MANDATE_AGREEMENT_EXPIRED) == "2025-12-31"


def test_a2_record_end_is_the_earlier_of_successor_and_valid_until():
    v1 = _rec("v1", "2026-01-01", "2027-12-31")
    v2 = _rec("v2", "2027-01-01", version=2, supersedes="v1")
    assert ct.fee_agreement_record_end(v1, [v1, v2]) == "2026-12-31"
    assert ct.fee_agreement_validity(v1, [v1, v2]) == "gültig vom 01.01.2026 bis 31.12.2026"
    v1_short = _rec("v1", "2026-01-01", "2026-06-30")
    assert ct.fee_agreement_record_end(v1_short, [v1_short, v2]) == "2026-06-30"


def test_a8_firm_default_with_gaps_is_no_default():
    assert fa.firm_default_fee_present(DEFAULT) is True  # Positivkontrolle
    assert fa.firm_default_fee_present(DEFAULT_WITH_GAP) is False
    assert fa.firm_default_fee_present(None) is False
    records = [_rec("v1", "2026-01-01", "2027-01-02")]
    block = fa.fee_agreement_default_block(records, DEFAULT_WITH_GAP, "2027-01-03", None)
    assert block is not None and block["version_today"] is False  # Sperre statt Firmenvorgabe
    assert fa.fee_agreement_default_block(records, DEFAULT, "2027-01-03", None) is None


def test_a9_ended_text_follows_the_origin():
    record = _rec("v1", "2026-01-01", "2027-01-02")
    drift = {"current": None, "reason": "expired", "ended_on": "2027-01-02"}
    agreed = ct.fee_agreement_version_reference(fa.FEE_ORIGIN_AGREED_MANDATE, record, records=[record], drift=drift)
    recorded = ct.fee_agreement_version_reference(fa.FEE_ORIGIN_MANDATE_RECORDED, record, records=[record],
                                                  drift=drift)
    assert "Die Gebührenvereinbarung ist am 02.01.2027 abgelaufen; seither gilt die Firmenvorgabe." in agreed
    assert "Das erfasste Gebührenmodell ist am 02.01.2027 abgelaufen; seither gilt die Firmenvorgabe." in recorded
    assert "Gebührenvereinbarung ist am" not in recorded


@pytest.fixture()
def proof_session(tmp_path):
    from models.onsite_signature import OnsiteSignatureEvidence
    from models.review import ContractDocument
    engine = create_engine(f"sqlite:///{tmp_path / 'proof.db'}")
    ContractDocument.__table__.create(engine)
    OnsiteSignatureEvidence.__table__.create(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        yield s
    engine.dispose()


def test_a4_evidence_date_must_be_the_earliest_signature_day(proof_session):
    from core.client_signature_proof import client_signed_document
    from tests.test_client_signature_proof import _doc, _onsite, _rows
    s = proof_session
    doc = _doc(s, signature_client_signed_at="2026-12-15T10:00:00.000Z")
    _onsite(s, doc, signed_at="2026-12-10T10:00:00.000Z")  # zwei belegte Unterschriften

    def record(evidence_date):
        return {"id": "a1", "mandate_id": doc.mandate_id, "evidence_kind": fa.MANDATE_EVIDENCE_SIGNED,
                "evidence_document_id": doc.id, "evidence_document_sha256": doc.checksum_sha256,
                "valid_from": "2027-01-01", "evidence_date": evidence_date}

    ok = fa.with_client_evidence(_rows(s), record("2026-12-10"), client_signed_document)
    later = fa.with_client_evidence(_rows(s), record("2026-12-15"), client_signed_document)
    assert ok["client_evidence_ok"] is True  # fruehester Unterschriftstag
    assert later["client_evidence_ok"] is False  # ein spaeterer Tag ist nicht der Nachweistag


def test_a5_advisor_route_never_sets_the_client_signature(world):
    """Die Kundenunterschrift laeuft nie ueber den Berater-Login: 403, nichts gesetzt
    (der Pruefwert der unterschriebenen Bytes bleibt leer, der Nachweis zaehlt nicht)."""
    from models.review import ContractDocument
    w = world
    with w.sf() as s:
        doc = add_client_signed_contract(s, w.mid, signed_by_client=0)
        s.commit()
        doc_id = doc.id
    r = w.client.post(f"/mandates/{w.mid}/documents/{doc_id}/sign",
                      json={"signed_by_client": True, "signed_by_advisor": False, "signer_name": "Kunde",
                            "signature_image": "data:image/png;base64,iVBORw0KGgo="})
    assert r.status_code == 403, r.text[:300]
    with w.sf() as s:
        row = s.get(ContractDocument, doc_id)
        assert (row.signed_by_client, row.signature_client_document_sha256) == (0, None)


def test_a6_runtime_backfill_keeps_signed_bytes_and_is_fail_closed(tmp_path):
    import database
    from core.client_signature_proof import client_signed_document
    from database import Base
    from models.review import ContractDocument
    eng = create_engine(f"sqlite:///{tmp_path / 'bf.db'}")
    Base.metadata.create_all(eng)
    with eng.begin() as c:
        for name in [r[0] for r in c.execute(text(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='contract_documents'"))]:
            c.execute(text(f"DROP TRIGGER IF EXISTS {name}"))
        c.execute(text("ALTER TABLE contract_documents DROP COLUMN signature_client_document_sha256"))
    raw = b"%PDF-1.4 alt"
    good = hashlib.sha256(raw).hexdigest()
    cases = {"ok": (base64.b64encode(raw).decode(), good), "ohne_bytes": (None, good),
             "andere_bytes": (base64.b64encode(b"%PDF-1.4 anders").decode(), good),
             "ohne_checksum": (base64.b64encode(raw).decode(), None)}
    with eng.begin() as c:
        for name, (b64, chk) in cases.items():
            vals = dict(id=name, tenant_id="main", mandate_id="m1", document_type="Beratungsvertrag", title="V",
                        pdf_base64=b64, checksum_sha256=chk, status="Unterzeichnet", signed_by_advisor=1,
                        signed_by_client=1, signature_client_signed_at="2026-12-10T10:00:00.000Z", version=1,
                        created_at="2026-12-01T00:00:00.000Z", updated_at="2026-12-01T00:00:00.000Z",
                        created_by="u1")
            vals = {k: v for k, v in vals.items() if v is not None}
            c.execute(text(f"INSERT INTO contract_documents ({','.join(vals)}) "
                           f"VALUES ({','.join(':' + k for k in vals)})"), vals)
    database.ensure_runtime_columns(eng)
    with eng.connect() as c:
        rows = lambda sql, p: c.execute(text(sql), p).mappings().all()  # noqa: E731
        back = dict(c.execute(text("SELECT id, signature_client_document_sha256 FROM contract_documents")).all())
        got = {name: client_signed_document(rows, "m1", name, types=("Beratungsvertrag",)) is not None
               for name in cases}
    eng.dispose()
    assert back["ok"] == good  # der bereits unterzeichnete Bestand behaelt seinen Nachweis
    assert got == {"ok": True, "ohne_bytes": False, "andere_bytes": False, "ohne_checksum": False}
    assert {c.name for c in ContractDocument.__table__.columns} >= {"signature_client_document_sha256"}


def test_p2_2_depotcheck_and_backtest_warnings_print_no_instruction():
    """Hinweise, die die App mit Anweisung traegt (veraltete Strategie, fehlende
    Kostenbasis), erscheinen im Depotcheck- und Backtest-PDF nur als Tatsache."""
    from services.backtest_data import BACKTEST_COST_BASIS_NOT_RECORDED_TEXT
    from services.pdf.documents.depotcheck import _warning_lines
    stale = ("Soll-Allokation basiert auf einem früheren, nicht mehr aktuellen Risikoprofil -- Band-Vergleiche "
             "unten sind nicht aussagekräftig. Strategie neu berechnen.")
    lines = [p.text for p in _warning_lines([stale, "Bitte Kurse laden."])]
    assert len(lines) == 1 and "nicht aussagekräftig." in lines[0] and not INSTRUCTION.search(lines[0])
    assert INSTRUCTION.search(BACKTEST_COST_BASIS_NOT_RECORDED_TEXT)  # Positivkontrolle: App-Text mit Anweisung
    customer = ct.customer_gate_text(BACKTEST_COST_BASIS_NOT_RECORDED_TEXT)
    assert customer and "Backtest vor Gebühren" in customer and not INSTRUCTION.search(customer)


# --- Nachtrag (CTO): Kenntnisluecke, Imperativ am Satzende, Ueberschriften, KPI-Kachel ----------


@pytest.mark.parametrize("text", [
    "Kunde über Aktien informieren und dokumentieren.",
    "Aufklärung nachholen.",
    "Die Angaben zum Vermögen dokumentieren.",
    "Seit 01.06.2027 fehlt die Aufklärung; Kunde informieren.",
])
def test_nachtrag_filter_drops_imperative_infinitive_at_sentence_end(text):
    assert INSTRUCTION.search(text)  # Positivkontrolle: der Waechter sieht die Anweisung
    out = ct.customer_gate_text(text) or ""
    assert not INSTRUCTION.search(out), out
    # Tatsachen bleiben (kein Infinitiv am Satzende)
    assert ct.customer_gate_text("Information und Dokumentation erfolgen im Beratungsgespräch.") == \
        "Information und Dokumentation erfolgen im Beratungsgespräch."


def test_nachtrag_protocol_knowledge_gap_is_a_fact_not_an_instruction(monkeypatch):
    import services.knowledge_asset_class_gap as kg
    import services.portfolio_engine as pe
    assessment = SimpleNamespace(knowledge_instruments_json=None)
    monkeypatch.setattr(pe, "_current_risk_assessment_or_none", lambda db, mid: assessment)
    allocation = SimpleNamespace(sub_allocations_json=json.dumps([
        {"asset_class": "equities", "sub_asset_class": "Aktien Schweiz", "target_weight_bps": 7350}]))
    mandate = SimpleNamespace(id="m1", client=SimpleNamespace(client_classification="retail",
                                                             is_professional_opt_out=0))
    lines = kg.protocol_hints_for_mandate(None, mandate, allocation)
    label = kg.evaluate_knowledge_gaps(json.loads(allocation.sub_allocations_json), None)["findings"][0]["label"]
    # PK-33f (A1197e P2-3/P2-4): Hausregel (Dezimalpunkt) und kasusneutral
    assert lines == ["Anlageklasse Aktien (73.5 % der Strategie): keine Kenntnisse erfasst. "
                     "Vor einer Anlage ist eine Aufklärung erforderlich."]
    assert not any(INSTRUCTION.search(line) for line in lines)
    # die Handlung bleibt in App und Maske (Reasoning)
    result = kg.evaluate_knowledge_gaps(json.loads(allocation.sub_allocations_json), None)
    assert result["findings"][0]["action"] == f"Kunde über {label} informieren und dokumentieren."
    assert any("informieren und dokumentieren" in line for line in kg.reasoning_lines(result))


def test_nachtrag_protocol_titles_never_end_a_page():
    """PK-33f (A1197e P2-1): EIN Helfer (header.guard_headings) setzt vor jede
    Ueberschrift einen HeadingBreak; der Inhalt bleibt frei (kein keepWithNext)."""
    from reportlab.platypus import Paragraph, Spacer
    from services.pdf.components.header import HeadingBreak, guard_headings
    from services.pdf.documents.protokoll import _section_title
    title, gap, body, other = _section_title("Entscheide"), Spacer(1, 2), Paragraph("x"), _section_title("Weiter")
    out = guard_headings([Spacer(1, 1), title, gap, body, other])
    assert isinstance(out[1], HeadingBreak) and out[1]._chain == (title, gap, body)
    assert out[2:] == [title, gap, body, other]  # ohne Inhalt danach: kein Break
    assert not any(f.getKeepWithNext() for f in (title, gap, body, other))
    assert guard_headings(out) == out  # idempotent


def test_nachtrag_kpi_tile_names_the_missing_transaction_costs_on_its_own_line():
    from services.pdf.components.kostenausweis import _summary_metrics
    from services.pdf.components.advisory_palette import make_advisory_styles
    from tests.test_h318b_depotcheck import _not_disclosable_payload
    payload = _not_disclosable_payload()
    table = _summary_metrics(payload, payload.get("totals") or {}, make_advisory_styles(), compact=True)
    tiles = [cell for cell in table._cellvalues[0]]
    texts = [[row[0].getPlainText() for row in tile._cellvalues] for tile in tiles]
    labels = {t[0]: t[1:] for t in texts}
    assert labels["EINMALIG"][-1] == ct.TOTAL_WITHOUT_TRANSACTION_TEXT == labels["ERSTES JAHR"][-1]
    assert len(labels["LAUFEND P.A."]) == 1 and len(labels["ANLAGEBASIS"]) == 1
    for value in (labels["EINMALIG"][0], labels["ERSTES JAHR"][0]):
        assert value.startswith("CHF") and "(" not in value, value
    assert "((" not in " ".join(sum(texts, [])) and "))" not in " ".join(sum(texts, []))
