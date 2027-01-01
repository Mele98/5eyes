"""pk69g: Bedingungen der Pruefung A1182d (H-383) zu PR #1182.

P1-1  Ein unterschriebener Vertrag ist unveraenderlich: ein Nachdruck liefert
      exakt die Archivbytes, es entsteht keine neue Fassung und der
      Vertragsnachweis bleibt. Eine neue Fassung entsteht nur bei geaendertem
      Vertragsinhalt (Hash ueber alle Vertragstexte) und nur ausdruecklich;
      die alte Unterschrift bleibt sichtbar. Quelle ist immer der
      Formularvertrag. Echte DB-Zeilen, keine Nachweisfunktion gepatcht.
P2-1  Beratungsentscheid: Bestaetigungen je Mandatstyp (VV: Vermoegensverwalter,
      Verwaltungsentscheid; keine «Empfehlung»).
P2-2  Gespeicherter Vertrag nach Mandatstypwechsel: Entwurf mit Grund, Titel
      aus dem Typ.
"""
from __future__ import annotations

import base64
import re
import hashlib
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _seed, _snapshot_and_analysis, session_factory  # noqa: F401
from tests.test_pk69_customer_pdf_layout import _legal
from tests.test_pk69f_a1182c import _flat, _set_type, _stored_contract, _vertrag

SONDER = "Sonderklausel pk69g: Rückzahlung nur mit 30 Tagen Vorankündigung"


@pytest.fixture()
def w(session_factory):  # noqa: F811
    from tests.client_onboarding_fixture import confirm_test_kyc

    s = session_factory()
    m, adv = _seed(s, HOLD_A, EXT_A[:3])
    _snapshot_and_analysis(s, m, adv)
    _legal(s, m)
    confirm_test_kyc(s, m.client_id, actor_id=adv.id)
    s.commit()
    yield {"s": s, "m": m, "adv": adv}
    s.close()


def _rows(w):
    return w["s"].execute(text(
        "SELECT id, version, supersedes_id, signed_by_advisor, signed_by_client, pdf_base64 IS NOT NULL"
        " FROM contract_documents WHERE mandate_id = :m AND document_type = 'Beratungsvertrag'"
        " AND deleted_at IS NULL ORDER BY version, created_at"), {"m": w["m"].id}).fetchall()


def _archived_rows(w):
    return [r for r in _rows(w) if r[5]]


def _archive_bytes(w, doc_id) -> bytes:
    raw = w["s"].execute(text("SELECT pdf_base64 FROM contract_documents WHERE id = :d"), {"d": doc_id}).scalar()
    return base64.b64decode(raw)


def _client_esign(w, doc_id, ts="2027-01-02T09:00:00.000Z"):
    """Kunde unterschreibt per E-Signing (echte Zeile; die Kundensignatur hat
    keine eigene Route, der Nachweis liest genau diese Spalten)."""
    w["s"].execute(text(
        "UPDATE contract_documents SET status = 'Unterzeichnet', signed_by_advisor = 1, signed_by_client = 1,"
        " signature_client_signed_at = :t, signature_advisor_signed_at = :t, signed_at = :t,"
        " signature_client_document_sha256 = checksum_sha256 WHERE id = :d"),
        {"t": ts, "d": doc_id})
    w["s"].commit()


def _advisor_sign(w, doc_id, ts="2027-01-02T08:00:00.000Z"):
    w["s"].execute(text(
        "UPDATE contract_documents SET status = 'Teilweise unterzeichnet', signed_by_advisor = 1,"
        " signature_advisor_signed_at = :t, signed_at = :t WHERE id = :d"), {"t": ts, "d": doc_id})
    w["s"].commit()


def _concluded(w):
    from services.recommendation_release_gate import contract_concluded_for

    return contract_concluded_for(w["s"], w["m"].id)


def _form(w, sonder=SONDER, place="Zürich", day="2027-01-02", **extra):
    return _stored_contract(w, content={"ort_unterzeichnung": place, "vereinbarungs_datum": day,
                                        "sondervereinbarungen": sonder, **extra},
                            title="Beratungsvertrag – Anlageberatung")


def _first_archive(w, form):
    response = _vertrag(w, document_id=form)
    assert "X-Ares-Draft" not in response.headers, response.headers.get("X-Ares-Draft-Reasons")
    return response, response.headers["X-Ares-Contract-Document-Id"]


# ------------------------------------------------------------------ P1-1
def test_signed_contract_reprints_are_the_archive_bytes_and_keep_the_evidence(w):
    """Unterschrift -> 5 Abrufe (ohne Kennung, mit Formular, mit Archivkennung)
    -> 1 Fassung, Bytes identisch, ``contract_concluded_for`` bleibt gesetzt."""
    form = _form(w)
    first, archived = _first_archive(w, form)
    assert first.body == _archive_bytes(w, archived)  # Erstfassung = Archivbytes
    _client_esign(w, archived)
    concluded = _concluded(w)
    assert concluded == "2027-01-02T09:00:00.000Z"
    before = _rows(w)
    bodies = []
    for document_id in (None, form, archived, None, form):
        response = _vertrag(w, document_id=document_id)
        assert response.headers["X-Ares-Contract-Document-Id"] == archived
        assert response.headers["X-Ares-Contract-Signed"] == "true"
        bodies.append(response.body)
    assert all(body == _archive_bytes(w, archived) for body in bodies)
    assert hashlib.sha256(bodies[0]).hexdigest() == w["s"].execute(text(
        "SELECT checksum_sha256 FROM contract_documents WHERE id = :d"), {"d": archived}).scalar()
    assert _rows(w) == before and len(_archived_rows(w)) == 1
    assert _concluded(w) == concluded


def test_signed_contract_is_never_rendered_again(w, monkeypatch):
    """Kein neues Rendern: der Renderer wird beim Nachdruck nicht aufgerufen."""
    from services.pdf import reportlab_renderer

    form = _form(w)
    _response, archived = _first_archive(w, form)
    _client_esign(w, archived)

    def _boom(*_a, **_k):
        raise AssertionError("unterschriebener Vertrag neu gerendert")

    monkeypatch.setattr(reportlab_renderer.ReportLabRenderer, "render_vertrag", _boom)
    assert _vertrag(w).body == _archive_bytes(w, archived)


def test_advisor_signature_alone_freezes_the_contract(w):
    """Auch die Berater-Unterschrift allein macht die Fassung unveraenderlich:
    Nachdruck = Archivbytes (als unterschrieben gemeldet), eine Aenderung ist
    ohne ausdruecklichen Wunsch kein neuer Vertrag."""
    form = _form(w)
    _response, archived = _first_archive(w, form)
    _advisor_sign(w, archived)
    before = _rows(w)
    for document_id in (None, form, archived):
        response = _vertrag(w, document_id=document_id)
        assert response.body == _archive_bytes(w, archived)
        assert response.headers["X-Ares-Contract-Signed"] == "true"
    changed = _form(w, sonder="Geänderte Sonderklausel")
    with pytest.raises(HTTPException) as exc:
        _vertrag(w, document_id=changed)
    assert exc.value.status_code == 409 and exc.value.detail["client_signed_at"] is None
    assert set(before) <= set(_rows(w)) and len(_archived_rows(w)) == 1  # nur der neue Formularvertrag


def test_contract_archive_carries_every_contract_text(w):
    """Sondervereinbarung, Praeambel, Haftung, Titel, Mandatstyp und Inhalts-Hash
    im Archiv-``content_json``; die Sonderklausel steht im PDF."""
    from core.customer_terms import contract_default_texts

    response, archived = _first_archive(w, _form(w))
    meta = json.loads(w["s"].execute(text(
        "SELECT content_json FROM contract_documents WHERE id = :d"), {"d": archived}).scalar())
    title, preamble, liability = contract_default_texts("Anlageberatung")
    assert meta["sondervereinbarungen"] == SONDER
    assert (meta["document_title"], meta["praeambel"], meta["haftungsklausel"]) == (title, preamble, liability)
    assert meta["mandate_type"] == "Anlageberatung" and len(meta["contract_terms_hash"]) == 64
    assert meta["ort_unterzeichnung"] == "Zürich" and meta["vereinbarungs_datum"] == "2027-01-02"
    assert SONDER in _flat(response.body)


def test_changed_content_after_signature_is_a_new_contract_only_on_request(w):
    """Inhaltsaenderung nach der Unterschrift: 409 «Vertragsinhalt geändert»,
    nichts archiviert, Nachweis bleibt; mit ``neue_fassung`` die neue Fassung
    (ersetzt die alte, muss neu unterschrieben werden), die alte Unterschrift
    bleibt sichtbar."""
    from core.customer_terms import CONTRACT_SIGNED_CONTENT_CHANGED_TEXT
    from routers.review import list_documents

    form = _form(w)
    _response, signed = _first_archive(w, form)
    _client_esign(w, signed)
    changed = _form(w, sonder="Geänderte Sonderklausel")
    # juengster Formularvertrag (spaeter erfasst): ohne Kennung zaehlt trotzdem
    # die unterschriebene Fassung, nie still der neue Entwurf.
    w["s"].execute(text("UPDATE contract_documents SET created_at = '2027-01-02T23:59:00.000Z' WHERE id = :d"),
                   {"d": changed})
    w["s"].commit()
    before = _rows(w)
    with pytest.raises(HTTPException) as exc:
        _vertrag(w, document_id=changed)
    assert exc.value.status_code == 409
    assert exc.value.detail["reason_code"] == "CONTRACT_SIGNED_CONTENT_CHANGED"
    assert exc.value.detail["message"] == CONTRACT_SIGNED_CONTENT_CHANGED_TEXT
    assert exc.value.detail["signed_document_id"] == signed
    assert exc.value.detail["client_signed_at"] == "2027-01-02T09:00:00.000Z"
    assert _rows(w) == before and _concluded(w) is not None
    # Der Nachdruck der unterschriebenen Fassung bleibt moeglich.
    assert _vertrag(w).body == _archive_bytes(w, signed)

    from routers.pdf_reports import get_vertrag_pdf

    response = get_vertrag_pdf(w["m"].id, document_id=changed, neue_fassung=True, db=w["s"],
                               current_user=w["adv"])
    new_id = response.headers["X-Ares-Contract-Document-Id"]
    assert new_id != signed and response.headers["X-Ares-Contract-New-Version"] == "true"
    assert "Geänderte Sonderklausel" in _flat(response.body)
    archived = _archived_rows(w)
    assert [r[0] for r in archived] == [signed, new_id]
    assert archived[1][2] == signed and archived[1][1] == archived[0][1] + 1  # ersetzt die alte
    assert archived[0][4] == 1  # alte Unterschrift bleibt
    assert _concluded(w) is None  # neuer Vertrag: neue Unterzeichnung noetig
    listed = {d.id: d for d in list_documents(w["m"].id, db=w["s"], current_user=w["adv"])}
    assert listed[signed].signed_by_client == 1 and listed[signed].has_pdf
    assert listed[new_id].signed_by_client == 0 and listed[new_id].source_document_id == changed


def test_same_content_without_signature_reuses_the_archive(w):
    """Gleicher Inhalt ohne Unterschrift: dieselbe Archivfassung (idempotent,
    ihre Bytes), auch aus einem neuen Formular mit gleichem Inhalt und ohne
    Kennung."""
    form = _form(w)
    _response, archived = _first_archive(w, form)
    twin = _form(w)
    for document_id in (form, None, archived, twin, form):
        response = _vertrag(w, document_id=document_id)
        assert response.headers["X-Ares-Contract-Document-Id"] == archived
        assert response.body == _archive_bytes(w, archived)
    assert len(_archived_rows(w)) == 1


def test_changed_content_without_signature_is_a_new_version(w):
    form = _form(w)
    _response, first = _first_archive(w, form)
    response = _vertrag(w, document_id=_form(w, sonder=None))
    second = response.headers["X-Ares-Contract-Document-Id"]
    assert second != first and "X-Ares-Contract-New-Version" not in response.headers
    assert _archived_rows(w)[-1][2] == first


def test_contract_form_never_gets_superseded(w):
    """Die Kette besteht nur aus Archivfassungen: die erste Fassung ersetzt
    nicht den Formularvertrag (vorher ``supersedes_id`` = Formular)."""
    form = _form(w)
    _response, archived = _first_archive(w, form)
    row = w["s"].execute(text("SELECT supersedes_id, version FROM contract_documents WHERE id = :d"),
                         {"d": archived}).one()
    assert row == (None, 1)


def test_client_evidence_survives_reprints_for_the_strategy_wording(w):
    """Vertragswortlaut der Anlagestrategie (ctx.contract_concluded) bleibt nach
    Nachdrucken des Vertrags erhalten (A1182d G5: 5/5/7 -> 0/0/0)."""
    from routers.pdf_reports import _build_pdf_context

    form = _form(w)
    _response, archived = _first_archive(w, form)
    _client_esign(w, archived)
    assert _build_pdf_context(w["m"], w["adv"], w["s"], allocation_free=True, document="Anlagestrategie") \
        .contract_concluded is True
    for document_id in (None, form, archived):
        _vertrag(w, document_id=document_id)
    ctx = _build_pdf_context(w["m"], w["adv"], w["s"], allocation_free=True, document="Anlagestrategie")
    assert ctx.contract_concluded is True


def test_ambiguous_chain_or_broken_archive_bytes_fail_closed(w):
    """Integritaet: zwei Koepfe der Kette oder verletzte Archivbytes -> 409, nie
    still eine Auswahl oder ein frisches Rendern."""
    form = _form(w)
    _response, archived = _first_archive(w, form)
    _client_esign(w, archived)
    original = w["s"].execute(text("SELECT pdf_base64 FROM contract_documents WHERE id = :d"),
                              {"d": archived}).scalar()
    w["s"].execute(text("UPDATE contract_documents SET pdf_base64 = :b WHERE id = :d"),
                   {"b": base64.b64encode(b"%PDF-1.4 manipuliert").decode(), "d": archived})
    w["s"].commit()
    with pytest.raises(HTTPException) as exc:
        _vertrag(w)
    assert exc.value.detail["reason_code"] == "CONTRACT_ARCHIVE_INTEGRITY"
    w["s"].execute(text("UPDATE contract_documents SET pdf_base64 = :b WHERE id = :d"), {"b": original, "d": archived})
    w["s"].commit()
    w["s"].expire_all()
    assert _vertrag(w).body == _archive_bytes(w, archived)  # Bytes wieder heil: Nachdruck
    from tests.test_pk69f_a1182c import _archived

    _archived(w, client=False, status="Archiviert")  # zweiter Kopf der Kette
    with pytest.raises(HTTPException) as exc:
        _vertrag(w)
    assert exc.value.detail["reason_code"] == "CONTRACT_ARCHIVE_INTEGRITY"


def test_contract_terms_hash_covers_every_contract_text():
    """Inhalts-Hash: jede Vertragsangabe zaehlt, typisiert (None != "");
    Beratungsvermoegen und Herkunft nicht."""
    import dataclasses

    from services.document_archive import contract_terms_hash
    from services.pdf.base import VertragData

    base = VertragData(document_title="T", document_type="Beratungsvertrag", praeambel="P", haftungsklausel="H",
                       sondervereinbarungen=None, ort_unterzeichnung="Bern", vereinbarungs_datum="2027-01-02",
                       advisory_wealth_rappen=100, contract_clauses=(("A", "a"),), contract_catalog_version="1",
                       contract_template_hash="x" * 64, source_document_id="f-1")
    h = contract_terms_hash(base, "Anlageberatung")
    for field, value in (("document_title", "T2"), ("praeambel", "P2"), ("haftungsklausel", "H2"),
                         ("sondervereinbarungen", ""), ("ort_unterzeichnung", "Basel"),
                         ("vereinbarungs_datum", "2027-01-03"), ("contract_clauses", (("A", "b"),)),
                         ("contract_catalog_version", "2"), ("contract_template_hash", "y" * 64)):
        assert contract_terms_hash(dataclasses.replace(base, **{field: value}), "Anlageberatung") != h, field
    assert contract_terms_hash(base, "Vermögensverwaltung") != h
    assert contract_terms_hash(dataclasses.replace(base, advisory_wealth_rappen=200, source_document_id="f-2"),
                               "Anlageberatung") == h


def test_form_without_date_uses_its_capture_day_not_the_wall_clock(w):
    """Ohne Datum im Formular gilt der Erfassungstag (Zuerich), nie die Wanduhr
    (sonst waere jeder Tag ein neuer Vertragsinhalt)."""
    from routers.pdf_reports import _build_vertrag_data

    form = _stored_contract(w, content={"ort_unterzeichnung": "Bern"})
    data = _build_vertrag_data(w["m"], form, w["s"])
    assert data.vereinbarungs_datum == "2026-12-20"


# ------------------------------------------------------------------ P2-2
def test_contract_of_another_mandate_type_is_a_draft_with_reason(w):
    """Vertrag fuer Anlageberatung erfasst, Mandat danach VV: Entwurf mit Grund,
    Titel aus dem Typ, nichts archiviert; die Archivfassung eines anderen Typs
    ist nicht signierbar."""
    from services.recommendation_release_gate import CHANNEL_SIGNATURE, contract_layer_findings

    form = _form(w)
    _response, archived = _first_archive(w, form)
    _set_type(w, "Vermögensverwaltung")
    before = _rows(w)
    response = _vertrag(w, document_id=form)
    body = _flat(response.body)
    assert response.headers["X-Ares-Draft"] == "vertragsvorlage"
    assert "CONTRACT_MANDATE_TYPE_MISMATCH" in response.headers["X-Ares-Draft-Reasons"]
    assert "Vermögensverwaltungsvertrag" in body and "Anlageberatungsvertrag" not in body
    assert "Nicht zur Unterzeichnung" in body and _rows(w) == before
    from models.review import ContractDocument

    codes = [f["reason_code"] for f in contract_layer_findings(
        w["s"], w["m"], channel=CHANNEL_SIGNATURE, document=w["s"].get(ContractDocument, archived))]
    assert "CONTRACT_MANDATE_TYPE_MISMATCH" in codes


def test_contract_title_comes_from_the_mandate_type_not_the_stored_title(w):
    form = _stored_contract(w, content={"ort_unterzeichnung": "Bern", "vereinbarungs_datum": "2027-01-02"},
                            title="Irgendein Titel")
    body = _flat(_vertrag(w, document_id=form).body)
    assert "Anlageberatungsvertrag" in body and "Irgendein Titel" not in body


def test_contract_context_labels_per_mandate_type(w):
    """P3-2: im VV-Vertrag keine «Beratungsdatum/-ort/-hinweis»."""
    _set_type(w, "Vermögensverwaltung")
    form = _stored_contract(w, content={"ort_unterzeichnung": "Basel", "vereinbarungs_datum": "2027-01-02",
                                        "mandate_type": "Vermögensverwaltung"},
                            title="Vermögensverwaltungsvertrag – Vermögensverwaltung")
    body = _flat(_vertrag(w, document_id=form).body)
    assert "VERTRAGSDATUM" in body.upper() and "ORT DER UNTERZEICHNUNG" in body.upper()
    for word in ("BERATUNGSDATUM", "BERATUNGSORT", "BERATUNGSHINWEIS"):
        assert word not in body.upper(), word


# ------------------------------------------------------------------ P2-1
@pytest.mark.parametrize("mandate_type,role,decision", [
    ("Vermögensverwaltung", "Vermögensverwalter", "Verwaltungsentscheid"),
    ("Anlageberatung", "Berater", "Empfehlung"),
])
def test_decision_signoff_texts_follow_the_mandate_type(mandate_type, role, decision):
    from datetime import date

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_pk69f_a1182c import _signoff_data

    ctx = PDFContext(mandate_name="Test", advisor_name="Test", report_date=date(2027, 1, 2),
                     mandate_type=mandate_type, watermark_mode="none")
    data = _signoff_data(suitability_basis="risk_assessment", suitability_is_compliant=True)
    body = _flat(ReportLabRenderer().render_contract_signoff(ctx, data))
    assert f"Der {role} bestätigt, die Geeignetheit geprüft" in body
    assert f"Bestätigung durch Kunde und {role}" in body
    if mandate_type == "Vermögensverwaltung":
        assert "Der Berater bestätigt" not in body and "Empfehlung begründet" not in body
        assert "finale Empfehlung" not in body and "Verwaltungsentscheid begründet" in body
        assert "Ort, Datum / Vermögensverwalter" in body
    else:
        assert "Verwaltungsentscheid" not in body and "die Empfehlung begründet" in body


# ------------------------------------------------------------------ P2-3
@pytest.mark.parametrize("target,lo,hi", [
    (305, 305, 305), (4515, 4010, 5025), (305, 300, 400), (500, 499, 501), (1000, 1000, 2000), (0, 0, 0),
    (9950, 9949, 10000), (1, 0, 1), (3333, 3333, 3334),
])
def test_band_texts_always_contain_the_shown_target(target, lo, hi):
    """Orakel (Fraction, unabhaengig): Punktband = angezeigte Zielquote; sonst
    floor(min) und ceil(max) auf Zehntelprozent; die angezeigte Zielquote liegt
    im angezeigten Band."""
    import math
    from fractions import Fraction

    from core.presentation_rounding import band_pct_texts

    shown = f"{Fraction(target, 100):.1f} %"  # Ziel auf Zehntel, beliebige Rundung
    low, high = band_pct_texts(shown, target, lo, hi)
    if lo == hi == target:
        assert (low, high) == (shown, shown)
    else:
        assert low == f"{math.floor(Fraction(lo, 10)) / 10:.1f} %"
        assert high == f"{math.ceil(Fraction(hi, 10)) / 10:.1f} %"
    value = lambda text: Fraction(text.replace(" %", ""))  # noqa: E731
    for shown_target in {f"{math.floor(Fraction(target, 10)) / 10:.1f} %", f"{math.ceil(Fraction(target, 10)) / 10:.1f} %"}:
        lo_t, hi_t = band_pct_texts(shown_target, target, lo, hi)
        assert value(lo_t) <= value(shown_target) <= value(hi_t), (shown_target, lo_t, hi_t)


def test_band_texts_in_the_signoff_and_the_allocation_pdf_contain_the_target():
    """A1182d §7: Liquiditaet 305 bp (Punktband) in einer Allokation, deren
    grösster Rest die Liquiditaet abrundet: Zielquote 3.0 %, Band 3.0 % / 3.0 %
    (vorher 3.1 % / 3.1 %) -- Beratungsentscheid und Anlagestrategie gleich."""
    from datetime import date

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_pk69f_a1182c import _pages, _signoff_data

    alloc = {"equities": 4515, "bonds": 3015, "real_estate": 1215, "alternatives": 950, "liquidity": 305}
    bands = {"equities": (4000, 5000), "liquidity": (305, 305)}
    data = _signoff_data(target_allocation_bps=alloc, bucket_bands_bps=bands)
    ctx = PDFContext(mandate_name="Test", advisor_name="Test", report_date=date(2027, 1, 2))
    page = next(p for p in _pages(ReportLabRenderer().render_contract_signoff(ctx, data)) if "Band Min" in p)
    assert "Liquidität 3.0 % 3.0 % 3.0 %" in page, page[:900]
    assert "3.1 %" not in page


def test_band_texts_have_one_rule_in_app_and_pdf():
    """G4: die App (presentation-rounding.js) rechnet dieselben Bandtexte."""
    import shutil
    import subprocess
    from pathlib import Path

    from core.presentation_rounding import band_pct_texts

    if shutil.which("node") is None:
        pytest.skip("node not available")
    js = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "presentation-rounding.js"
    cases = [["3.0 %", 305, 305, 305], ["x", 4515, 4010, 5025], ["x", 500, 499, 501], ["x", 1000, 1000, 2000],
             ["x", 9950, 9949, 10000]]
    script = ("const R=require(" + json.dumps(str(js)) + ");process.stdout.write(JSON.stringify("
              + json.dumps(cases) + ".map(c=>R.bandPctTexts(c[0],c[1],c[2],c[3],1,{typography:'plain'}))))")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [list(band_pct_texts(*c)) for c in cases]
    main = (js.parent / "ares-main-09.js").read_text(encoding="utf-8")
    assert "AresRounding.bandPctTexts(pct," in main


# ------------------------------------------------------------------ P3-1
@pytest.mark.parametrize("sample", [
    "Sie stimmen zu.", "laut dem Vertrag", "gemäss dem Vertrag", "der unterzeichnete Vertrag",
    "die mit Ihnen abgestimmte Strategie", "einvernehmlich festgelegt", "die verein\u2013\nbarten Bandbreiten",
    "die verein\u2012\nbarten Bandbreiten",
])
def test_guard_closes_the_remaining_gaps(sample):
    from tests.customer_pdf_forbidden_patterns import contract_claim_hits

    assert contract_claim_hits(sample), sample


def test_guard_dates_with_figure_and_en_dash_and_neutral_dashes():
    from tests.customer_pdf_forbidden_patterns import contract_claim_hits, forbidden_hits

    assert forbidden_hits("Datum 2027\u201201\u201202") and forbidden_hits("Datum 2027\u201301\u201302")
    for neutral in ("76.0 % \u2013 85.0 %", "Beratungsvertrag \u2013 Anlageberatung", "nach dem Vertrag mit Ihnen."):
        assert forbidden_hits(neutral) == [] and contract_claim_hits(neutral) == [], neutral


def test_contract_signed_but_strategy_open_still_guards_the_strategy_claims():
    """Vierter Zustand: Vertrag unterschrieben, Strategie offen -- Vertragswortlaut
    frei, «vereinbarte Bandbreiten» nicht."""
    from tests.customer_pdf_forbidden_patterns import (
        CONTRACT_STATE_CLIENT_SIGNED, CONTRACT_STATE_CONTRACT_ONLY, contract_claim_hits,
    )

    assert contract_claim_hits("gemäss Ihrem Vertrag", state=CONTRACT_STATE_CONTRACT_ONLY) == []
    assert contract_claim_hits("innerhalb der vereinbarten Bandbreiten", state=CONTRACT_STATE_CONTRACT_ONLY)
    assert contract_claim_hits("die mit Ihnen abgestimmte Strategie", state=CONTRACT_STATE_CONTRACT_ONLY)
    assert contract_claim_hits("innerhalb der vereinbarten Bandbreiten", state=CONTRACT_STATE_CLIENT_SIGNED) == []


# ------------------------------------------------------------------ P3-3 / P3-6
def test_signoff_sub_classes_of_an_unknown_class_fail_closed():
    from routers.pdf_reports import _signoff_sub_allocations

    amounts = {"equities": 100_000_00}
    rows = _signoff_sub_allocations([{"asset_class": "Alternative Anlagen", "sub_asset_class": "Gold",
                                      "target_weight_bps": 500, "target_amount_rappen": 1}],
                                    {**amounts, "alternatives": 5_000_00})
    assert rows[0]["amount_rappen"] == 5_000_00  # Etikett der App ist bekannt
    with pytest.raises(ValueError):
        _signoff_sub_allocations([{"asset_class": "Rohstoffe", "sub_asset_class": "Gold",
                                   "target_weight_bps": 500, "target_amount_rappen": 1}], amounts)


def test_signoff_uses_one_label_for_alternatives():
    from datetime import date

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_pk69f_a1182c import _pages, _signoff_data

    ctx = PDFContext(mandate_name="Test", advisor_name="Test", report_date=date(2027, 1, 2))
    page = next(p for p in _pages(ReportLabRenderer().render_contract_signoff(ctx, _signoff_data()))
                if "Band Min" in p)
    table = page[page.index("Hauptanlageklasse"):]
    assert "Alternative Anlagen" in table and re.search(r"Alternative (?!Anlagen)", table) is None, table[:600]


# ------------------------------------------------------------------ P3-5
def test_band_deviation_box_stays_under_the_table_when_it_fits():
    from datetime import date

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_pk69f_a1182c import _pages, _signoff_data

    deviation = dict(band_house_deviations=[{"bucket": "equities", "bucket_label": "Aktien", "mandate_min_bps": 6500,
                                             "mandate_max_bps": 8000, "house_min_bps": 3000, "house_max_bps": 6000}],
                     band_house_profile="Ausgewogen", band_deviation_reason="Kunde hält Immobilien.")
    ctx = PDFContext(mandate_name="Test", advisor_name="Test", report_date=date(2027, 1, 2))

    def _where(data):
        pages = _pages(ReportLabRenderer().render_contract_signoff(ctx, data))
        box = [i for i, p in enumerate(pages) if "Begründung: Kunde hält Immobilien." in p]
        own = [i for i, p in enumerate(pages) if "Bandbreiten ausserhalb des Risikoprofils" in p]
        subs = next(i for i, p in enumerate(pages) if "Subanlageklassen und Ausrichtung" in p)
        return box, own, subs, pages

    # Wenige Subklassen: der Kasten steht unter den Subklassen (gleiches Thema),
    # keine eigene, zu drei Vierteln leere Seite.
    box, own, subs, pages = _where(_signoff_data(**deviation))
    assert box == [subs] and own == [], (box, own, subs)
    # Viele Subklassen: der Kasten folgt als Ganzes (nie halber Kasten) nach
    # den Subklassen; eine eigene Seite hat den Kopf.
    many = [{"asset_class": "equities", "sub_asset_class": f"Aktien Region {i}", "weight_bps": 100,
             "amount_rappen": 100_00} for i in range(30)]
    box, own, subs, pages = _where(_signoff_data(sub_allocations=many, **deviation))
    assert len(box) == 1 and box[0] > subs, (box, subs)
    page = pages[box[0]]
    assert "Abweichung vom Eignungsrahmen des Risikoprofils" in page
    assert own == [] or (own == box and "KUNDENDOSSIER" in page)


# ------------------------------------------------------------------ P3-4
def test_protocol_client_signature_reads_the_one_evidence_rule(w):
    """Protokoll «client_signed» mit Dokument: dieselbe Regel wie Vertrag und
    Strategie (abgeschlossen, Bytes = Pruefwert, nicht ersetzt) statt der Flags."""
    import inspect

    import routers.review as review
    from models.review import ContractDocument
    from tests.test_pk69f_a1182c import _archived, _retire

    def signed_at(doc):
        return review._client_signed_at_of(w["s"], w["m"].id, w["s"].get(ContractDocument, doc))

    # pk69h (A1182e P3-2): je Fall genau eine Kette (mehrere Koepfe zaehlen nie).
    at = {}
    for name, kw in (("ok", {"pdf": b"%PDF-1.4 protokoll ok"}),
                     ("partial", {"status": "Teilweise unterzeichnet", "pdf": b"%PDF-1.4 teil"}),
                     ("broken", {"checksum": "0" * 64, "pdf": b"%PDF-1.4 kaputt"})):
        doc = _archived(w, doc_type="Beratungsprotokoll", **kw)
        at[name] = signed_at(doc)
        _retire(w, doc)
    old = _archived(w, doc_type="Beratungsprotokoll", pdf=b"%PDF-1.4 alt")
    _archived(w, doc_type="Beratungsprotokoll", client=False, status="Archiviert", supersedes=old,
              pdf=b"%PDF-1.4 neu", version=2)
    at["old"] = signed_at(old)
    assert at == {"ok": "2026-12-20T09:00:00.000Z", "partial": None, "broken": None, "old": None}
    source = inspect.getsource(review)
    assert source.count("_client_signed_at_of(db, mandate_id, linked_document)") == 3
    assert "linked_document.signed_by_client" not in source


# ------------------------------------------------------------------ Geschwister (P1-1 Punkt 6)
def _doc_rows(w, doc_type):
    return w["s"].execute(text(
        "SELECT id, version, supersedes_id FROM contract_documents WHERE mandate_id = :m AND document_type = :t"
        " AND deleted_at IS NULL AND pdf_base64 IS NOT NULL ORDER BY version, created_at"),
        {"m": w["m"].id, "t": doc_type}).fetchall()


def test_signed_strategy_and_client_information_survive_reprints(w):
    """Geschwister: eine unterschriebene Anlagestrategie und die Kundeninformation
    werden durch Nachdrucke nie ersetzt (gleicher Inhalts-Hash -> dieselbe Zeile,
    echte Archivschreiber, echte Zeilen)."""
    from routers.pdf_reports import get_kundeninformation_pdf
    from services.document_archive import archive_generated_pdf
    from tests.test_h306_dc_rechnung import _request

    def _strategy_print():
        return archive_generated_pdf(
            w["s"], mandate_id=w["m"].id, document_type="Anlagestrategie", title="Anlagestrategie",
            pdf_bytes=b"%PDF-1.4 strategie pk69g", content_hash="c" * 64, current_user=w["adv"])

    first = _strategy_print()
    _client_esign(w, first.id)
    strategy = _doc_rows(w, "Anlagestrategie")
    get_kundeninformation_pdf(w["m"].id, _request(), db=w["s"], current_user=w["adv"])
    info = _doc_rows(w, "Kundeninformation")
    for _ in range(3):
        assert _strategy_print().id == first.id
        get_kundeninformation_pdf(w["m"].id, _request(), db=w["s"], current_user=w["adv"])
    assert _doc_rows(w, "Anlagestrategie") == strategy and len(strategy) == 1
    assert _doc_rows(w, "Kundeninformation") == info and len(info) == 1, info
