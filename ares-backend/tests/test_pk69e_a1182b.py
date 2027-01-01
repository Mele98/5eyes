"""pk69e: Bedingungen der Pruefung A1182b (H-364) zu PR #1182.

P1-1  Vertragsabschluss nur mit Kundenunterschrift; «vereinbarte Strategie/
      Bandbreiten» zusaetzlich an Lauf und Fassung gebunden. Echte DB-Zeilen,
      kein Monkeypatch des Nachweises (A1182b: «Tests mit echten Zeilen»).
P2-2  Protokollzeilen TT.MM.JJJJ, ohne Pruefwert.
P2-4  Bandbreiten-Abweichung vor dem Kundennachweis neutral.
P2-5  «Kapitalzuflüsse & Ziele» zeigt die erfassten Ausgaben (dieselbe Quelle
      wie die Projektion), nie «nichts erfasst».
P2-6  Kenntnisluecke im Kundenprotokoll in Kundensprache.
P3    Vertrags-PDF ohne document_id nur aus dem Beratungsvertrag; Kundensprache
      fuer IC-Vermerk, Kapitalmarktannahmen und Szenariovergleich.
"""
from __future__ import annotations

import json
import re
from io import BytesIO

import pytest
from sqlalchemy import text

from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _request, _seed, _snapshot_and_analysis, session_factory  # noqa: F401,E501
from tests.test_pk69_customer_pdf_layout import _legal

_SEQ: list[str] = []
T0, T1, T2 = "2026-06-01T10:00:00.000Z", "2026-06-02T10:00:00.000Z", "2026-06-03T10:00:00.000Z"


def _flat(pdf: bytes) -> str:
    from pypdf import PdfReader

    return " ".join(" ".join((p.extract_text() or "") for p in PdfReader(BytesIO(pdf)).pages).split())


def _doc(s, m, adv, *, doc_type="Beratungsvertrag", advisor=0, client=0, at=T1, client_at=None,
         deleted=None, ta=None) -> str:
    from database import new_uuid
    from models.review import ContractDocument

    import base64
    import hashlib

    doc_id = new_uuid()
    signed = bool(advisor or client)
    _SEQ.append(doc_id)
    # pk69f (A1182c P3-1): archivierte Bytes mit Pruefwert -- die eine
    # Nachweisregel (core.client_signature_proof) prueft sie bei jedem Lesen.
    pdf = f"%PDF-1.4 {doc_type} {doc_id}".encode()
    created = f"2099-01-01T10:00:{len(_SEQ):02d}.000Z"  # streng steigend, juenger als jedes Archiv
    # pk69h (A1182e P2-1/P2-3/P3-2): ein Vertrag traegt seinen Mandatstyp und
    # ersetzt -- wie im Archivpfad -- die juengste nicht geloeschte Fassung
    # (eindeutige Kette; zwei Wurzeln waeren mehrdeutig und kein Nachweis).
    content = json.dumps({"mandate_type": m.mandate_type}) if doc_type == "Beratungsvertrag" else None
    prev = s.execute(text("SELECT id FROM contract_documents WHERE mandate_id = :m AND document_type = :t"
                          " AND deleted_at IS NULL ORDER BY created_at DESC LIMIT 1"),
                     {"m": m.id, "t": doc_type}).scalar() if doc_type == "Beratungsvertrag" and not deleted else None
    s.add(ContractDocument(
        content_json=content, supersedes_id=prev,
        id=doc_id, mandate_id=m.id, document_type=doc_type, title=f"Test {doc_type}",
        status="Unterzeichnet" if client else ("Teilweise unterzeichnet" if advisor else "Entwurf"),
        signed_by_advisor=advisor, signed_by_client=client, signed_at=at if signed else None,
        signature_client_signed_at=(client_at or at) if client else None,
        signature_client_document_sha256=hashlib.sha256(pdf).hexdigest() if client else None,
        deleted_at=deleted, created_by=adv.id, bound_target_allocation_id=ta,
        created_at=created, updated_at=created,
        pdf_base64=base64.b64encode(pdf).decode(), checksum_sha256=hashlib.sha256(pdf).hexdigest(),
    ))
    s.commit()
    return doc_id


def _onsite(s, m, doc_id, *, role="client", at=T0, doc_type="Beratungsvertrag"):
    from database import new_uuid
    from models.onsite_signature import OnsiteSignatureEvidence

    row = OnsiteSignatureEvidence()
    for column in OnsiteSignatureEvidence.__table__.columns:
        if not column.nullable and column.default is None and column.server_default is None:
            setattr(row, column.name, 0 if str(column.type).upper().startswith(("INT", "BIGINT")) else "x")
    advisor_id = s.execute(text("SELECT advisor_id FROM clients WHERE id = :c"), {"c": m.client_id}).scalar()
    row.id, row.transaction_id, row.mandate_id, row.client_id = new_uuid(), new_uuid(), m.id, m.client_id
    row.document_id, row.document_type, row.signer_role, row.signed_at = doc_id, doc_type, role, at
    row.advisor_id = advisor_id
    # pk69f (A1182c P3-1): Vor-Ort-Nachweis an Pruefwert, Fassung und Ausweis gebunden.
    checksum, version = s.execute(text("SELECT checksum_sha256, version FROM contract_documents WHERE id = :d"),
                                  {"d": doc_id}).one()
    row.final_document_hash = row.displayed_document_hash = checksum
    row.document_version, row.identity_check_result, row.id_document_valid = version, "verified", 1
    from services.recommendation_release_gate import mandate_tenant_id

    row.tenant_id = mandate_tenant_id(s, m)
    s.add(row)
    s.commit()


def _publish(s, *, mid, envelope_id, envelope_hash, doc_id, advisor_id, render_hash=None):
    """Echte Auslieferungszeile (Kanal PDF) des Strategie-Dokuments unter dem
    versiegelten Entscheid (Trigger pruefen Siegel und Hash)."""
    from database import new_uuid

    tenant = s.execute(text("SELECT tenant_id FROM advisory_decision_envelopes WHERE id = :e"),
                       {"e": envelope_id}).scalar()
    render_hash = render_hash or s.execute(text("SELECT checksum_sha256 FROM contract_documents WHERE id = :d"),
                                           {"d": doc_id}).scalar()  # pk69f: Bytes der Auslieferung = Archiv
    seq = s.execute(text("SELECT COALESCE(MAX(channel_sequence), 0) + 1 FROM advisory_channel_publications "
                         "WHERE mandate_id = :m"), {"m": mid}).scalar()
    s.execute(text(
        "INSERT INTO advisory_channel_publications (id, tenant_id, mandate_id, envelope_id, channel, artifact_id,"
        " schema_version, channel_payload_hash, render_hash, rounding_policy_version, bound_envelope_hash,"
        " parameter_contract_version, parameter_set_hash, goal_metric_contract_version, goal_metric_payload_hash,"
        " status, created_at, created_by, channel_sequence) VALUES (:id, :t, :m, :e, 'PDF', :a,"
        " 'ares/channel-publication/1', :h, :rh, 'v1', :eh, 'v1', :h, 'v1', :h, 'PUBLISHED', :now, :u, :seq)"),
        {"id": new_uuid(), "t": tenant, "m": mid, "e": envelope_id, "a": doc_id, "h": "1" * 64, "rh": render_hash,
         "eh": envelope_hash, "now": T0, "u": advisor_id, "seq": seq})
    s.commit()


@pytest.fixture()
def world(session_factory):  # noqa: F811
    """Versiegelter Entscheid (CCX-P2-Fixture), dazu eine Anlagestrategie der
    gerenderten Soll-Allokation, ausgeliefert unter genau diesem Entscheid."""
    from models.users import User
    from routers.pdf_reports import _channel_decision
    from tests.test_ccx_p2_invalidation import _ids

    ids = _ids(session_factory, "pk69e")
    s = session_factory()
    from models.mandates import Mandate

    m = s.query(Mandate).filter_by(id=ids["mid"]).one()
    adv = s.query(User).filter(User.id == ids["advisor"]).one()
    eh = s.execute(text("SELECT envelope_hash FROM advisory_decision_envelopes WHERE id = :e"),
                   {"e": ids["envelope"]}).scalar()
    strategy = _doc(s, m, adv, doc_type="Anlagestrategie", ta=ids["ta"])
    _publish(s, mid=m.id, envelope_id=ids["envelope"], envelope_hash=eh, doc_id=strategy, advisor_id=adv.id)
    decision = _channel_decision(s, m, refresh=True)
    yield {"s": s, "m": m, "adv": adv, "strategy": strategy, "ta": ids["ta"], "eh": eh, "decision": decision}
    s.close()


@pytest.fixture()
def foundation(session_factory):  # noqa: F811
    """Fall «foundation» der Layout-Fixture (Bestand, Rechtsangaben)."""
    from routers.pdf_reports import get_anlagestrategie_pdf

    s = session_factory()
    m, adv = _seed(s, HOLD_A, EXT_A[:3])
    _snapshot_and_analysis(s, m, adv)
    _legal(s, m)
    get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=adv)
    yield {"s": s, "m": m, "adv": adv}
    s.close()


def _client_signs(s, doc_id, at=T2):
    s.execute(text("UPDATE contract_documents SET signed_by_client = 1, signature_client_signed_at = :t, "
                   "signed_at = COALESCE(signed_at, :t), status = 'Unterzeichnet',"
                   " signature_client_document_sha256 = checksum_sha256 WHERE id = :d"),
              {"t": at, "d": doc_id})
    s.commit()


def _flags(w):
    """Was der PDF-Kontext aus den Zeilen liest (Vertrag, Strategie vereinbart)."""
    from services.recommendation_release_gate import contract_concluded_for

    concluded = contract_concluded_for(w["s"], w["m"].id) is not None
    return concluded, bool(concluded and _agreed(w))


def test_pdf_context_reads_the_rows(world):
    """Der PDF-Kontext (routers.pdf_reports._build_pdf_context) liest dieselben
    Zeilen -- ohne Monkeypatch: vor dem Nachweis neutral; mit Kundenvertrag
    «Vertrag»; «vereinbart» nur mit freigebbarem Entscheid (hier ist die
    Allokation nicht publizierbar: fail-closed, auch mit unterschriebener
    Strategie). Den Durchstich mit freigegebenem Entscheid belegt G5 (Backend)."""
    from routers.pdf_reports import _build_pdf_context

    s, m, adv = world["s"], world["m"], world["adv"]
    ctx = _build_pdf_context(m, adv, s, document="Anlagestrategie")
    assert (ctx.contract_concluded, ctx.strategy_agreed) == (False, False)
    _doc(s, m, adv, advisor=1, at=T1)
    ctx = _build_pdf_context(m, adv, s, document="Anlagestrategie")
    assert (ctx.contract_concluded, ctx.strategy_agreed) == (False, False)
    _doc(s, m, adv, client=1, at=T1)
    _client_signs(s, world["strategy"])
    assert _agreed(world), "Zeilen belegen die Fassung"
    ctx = _build_pdf_context(m, adv, s, document="Anlagestrategie")
    assert world["decision"].ok is False
    assert (ctx.contract_concluded, ctx.strategy_agreed) == (True, False)
    assert ctx.strategy_wording_agreed is False


def _agreed(w, **over):
    from services.recommendation_release_gate import strategy_agreed_for

    kw = {"target_allocation_id": w["ta"], "envelope_hash": w["eh"], **over}
    return strategy_agreed_for(w["s"], w["m"].id, **kw)


# ---------------------------------------------------------------- P1-1


def test_advisor_signature_alone_never_concludes_the_contract(world):
    from services.recommendation_release_gate import contract_concluded_at, contract_concluded_for

    s, m, adv = world["s"], world["m"], world["adv"]
    assert _flags(world) == (False, False)
    _doc(s, m, adv, advisor=1, at=T1)
    # Alte Semantik (nur Zeitlage der Kundeninformation): irgendeine Unterschrift.
    assert contract_concluded_at(s, m.id) == T1
    assert contract_concluded_for(s, m.id) is None
    assert _flags(world) == (False, False)


def test_client_signature_concludes_contract_but_not_the_strategy(world):
    from services.recommendation_release_gate import contract_concluded_for

    s, m, adv = world["s"], world["m"], world["adv"]
    _doc(s, m, adv, advisor=1, client=1, at=T1, client_at=T2)
    assert contract_concluded_for(s, m.id) == T2  # Zeitpunkt der KUNDEN-Unterschrift
    assert _flags(world) == (True, False)
    assert not _agreed(world)


def test_strategy_agreed_needs_client_signed_strategy_of_this_run_and_version(world):
    s, m, adv = world["s"], world["m"], world["adv"]
    _doc(s, m, adv, client=1, at=T1)
    _client_signs(s, world["strategy"])
    assert _agreed(world)
    assert _flags(world) == (True, True)
    # Andere Fassung (Entscheid) oder andere Soll-Allokation: nicht vereinbart.
    assert not _agreed(world, envelope_hash="0" * 64)
    assert not _agreed(world, target_allocation_id="ta-andere")
    assert not _agreed(world, envelope_hash=None)


def test_strategy_agreed_needs_the_delivered_bytes(world):
    """pk69f (A1182c P3-1): die Auslieferung unter dem Entscheid muss genau die
    archivierten Bytes tragen (render_hash = Pruefwert); eine Kanalzeile mit
    anderem render_hash belegt die Fassung nicht."""
    s, m, adv = world["s"], world["m"], world["adv"]
    _doc(s, m, adv, client=1, at=T1)
    envelope_id = s.execute(text("SELECT envelope_id FROM advisory_channel_publications WHERE artifact_id = :d"),
                            {"d": world["strategy"]}).scalar()
    # pk69h (A1182e P3-2): je Fall genau ein Kettenkopf (zwei Wurzeln waeren
    # mehrdeutig und schon deshalb kein Nachweis).
    _set_deleted(s, world["strategy"], T1)
    other = _doc(s, m, adv, doc_type="Anlagestrategie", ta=world["ta"])
    _publish(s, mid=m.id, envelope_id=envelope_id, envelope_hash=world["eh"], doc_id=other, advisor_id=adv.id,
             render_hash="2" * 64)
    _client_signs(s, other)
    assert not _agreed(world)  # Kanalzeile mit fremden Bytes
    _set_deleted(s, other, T1)
    _set_deleted(s, world["strategy"], None)
    _client_signs(s, world["strategy"])
    assert _agreed(world)  # Gegenprobe: dieselbe Fassung mit den archivierten Bytes


def _set_deleted(s, doc_id, at):
    s.execute(text("UPDATE contract_documents SET deleted_at = :t WHERE id = :d"), {"t": at, "d": doc_id})
    s.commit()


def test_signed_strategy_without_contract_is_not_agreed(world):
    _client_signs(world["s"], world["strategy"])
    assert not _agreed(world)
    assert _flags(world) == (False, False)


def test_deleted_contract_is_no_evidence(world):
    from services.recommendation_release_gate import contract_concluded_at, contract_concluded_for

    s, m, adv = world["s"], world["m"], world["adv"]
    _doc(s, m, adv, client=1, at=T0, deleted=T1)
    assert contract_concluded_for(s, m.id) is None
    assert contract_concluded_at(s, m.id) is None
    # M3-Gegenprobe: ein spaeterer gueltiger Vertrag zaehlt, der geloeschte fruehere nicht.
    _doc(s, m, adv, client=1, at=T2)
    assert contract_concluded_for(s, m.id) == T2
    assert contract_concluded_at(s, m.id) == T2


def test_other_document_types_are_no_contract(world):
    from services.recommendation_release_gate import contract_concluded_at, contract_concluded_for

    s, m, adv = world["s"], world["m"], world["adv"]
    _doc(s, m, adv, doc_type="Sonstiges", client=1, at=T0)
    _doc(s, m, adv, doc_type="Risikoprofilierung", client=1, at=T0)
    assert contract_concluded_for(s, m.id) is None
    assert contract_concluded_at(s, m.id) is None  # M8: Typfilter
    # Eine unterschriebene Anlagestrategie ist kein Vertrag (fuer den Kundentext).
    _client_signs(s, world["strategy"], at=T1)
    assert contract_concluded_for(s, m.id) is None
    assert contract_concluded_at(s, m.id) == T1  # Gate-Liste: Strategie gehoert zur Vertragsschicht
    assert _flags(world) == (False, False)


def test_earliest_signature_wins(world):
    from services.recommendation_release_gate import contract_concluded_at, contract_concluded_for

    s, m, adv = world["s"], world["m"], world["adv"]
    first = _doc(s, m, adv, client=1, at=T2)
    _doc(s, m, adv, client=1, at=T1)
    # pk69h (A1182e P3-2): nur der Kettenkopf belegt; die ersetzte Fassung zaehlt
    # nicht mehr (ihre Unterschrift galt der alten Fassung).
    assert contract_concluded_for(s, m.id) == T1
    assert contract_concluded_at(s, m.id) == T1  # M2: MIN, nicht MAX
    s.execute(text("UPDATE contract_documents SET supersedes_id = NULL WHERE id != :d AND mandate_id = :m"
                   " AND document_type = 'Beratungsvertrag'"), {"d": first, "m": m.id})
    s.commit()
    assert contract_concluded_for(s, m.id) is None  # zwei Wurzeln: mehrdeutig, kein Nachweis


def test_onsite_evidence_counts_only_for_the_client_on_a_contract(world):
    from services.recommendation_release_gate import contract_concluded_for

    s, m, adv = world["s"], world["m"], world["adv"]
    contract = _doc(s, m, adv)  # unsigniert
    _onsite(s, m, contract, role="advisor", at=T0)
    assert contract_concluded_for(s, m.id) is None
    other = _doc(s, m, adv, doc_type="Sonstiges")
    _onsite(s, m, other, role="client", at=T0, doc_type="Beratungsvertrag")
    assert contract_concluded_for(s, m.id) is None  # Dokumentart des Archivs zaehlt
    _onsite(s, m, contract, role="client", at=T1)
    assert contract_concluded_for(s, m.id) == T1


# ---------------------------------------------------------------- P2-2


def test_protocol_lines_use_swiss_dates_without_check_values():
    from core.customer_terms import protocol_cost_disclosure_line, protocol_suitability_warning_line

    assert protocol_cost_disclosure_line("2026-12-30T21:00:04.123Z") == "Kostenausweis ex ante vom 30.12.2026."
    assert protocol_cost_disclosure_line(None) == "Kostenausweis ex ante vom ohne Datum."
    line = protocol_suitability_warning_line("2026-12-30T21:00:04Z", True)
    assert line == "Warnhinweis zur Eignungsprüfung abgegeben (30.12.2026); Kunde hält am Vorgehen fest."
    for value in (line, protocol_cost_disclosure_line("2026-12-30T21:00:04Z")):
        assert not re.search(r"[0-9a-f]{8,}|\d{4}-\d{2}-\d{2}|T\d\d:", value), value


# ---------------------------------------------------------------- P2-4


def test_band_deviation_wording_is_neutral_before_client_evidence():
    from core.customer_terms import band_deviation_texts
    from tests.customer_pdf_forbidden_patterns import contract_claim_hits

    intro, column = band_deviation_texts(False, "Ausgewogen")
    assert "abweichende Bandbreite" in intro and column == "Bandbreite dieser Strategie"
    assert contract_claim_hits(f"{intro} {column}") == []
    agreed_intro, agreed_column = band_deviation_texts(True, "Ausgewogen")
    assert agreed_column == "Vereinbarte Bandbreite" and contract_claim_hits(agreed_column)
    assert agreed_intro != intro


# ---------------------------------------------------------------- P2-5


def test_cashflow_page_shows_the_captured_expense(foundation):
    """Fall mit erfasster Ausgabe: S. «Kapitalzuflüsse & Ziele» zeigt sie (dieselbe
    Zeile wie die Projektion) und sagt nie «Noch keine Cashflow-Ereignisse»."""
    from models.wealth import Cashflow
    from routers.pdf_reports import _build_anlagestrategie_data

    world = foundation
    s, m = world["s"], world["m"]
    expense = s.query(Cashflow).filter(Cashflow.client_id == m.client_id, Cashflow.deleted_at.is_(None),
                                       Cashflow.cashflow_type == "Expense").first()
    if expense is None:
        from database import new_uuid

        s.add(Cashflow(id=new_uuid(), client_id=m.client_id, cashflow_type="Expense", label="Lebenshaltung (fiktiv)",
                       amount_rappen=60_000_00, frequency="jährlich", valid_from="2027-01-01",
                       is_active=1, is_included=1))
        s.commit()
    data = _build_anlagestrategie_data(m, s)
    names = [row["name"] for row in data.cashflow_outflows]
    assert names, "erfasste Ausgabe fehlt im Strategiedokument"
    from routers.pdf_reports import get_anlagestrategie_pdf

    flat = _flat(get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=world["adv"]).body)
    assert "Noch keine Cashflow-Ereignisse" not in flat
    assert "Kapitalabflüsse" in flat and names[0] in flat


# ---------------------------------------------------------------- P2-6


def test_knowledge_gap_protocol_line_is_customer_language():
    from core.customer_terms import knowledge_gap_customer_line
    from tests.customer_pdf_forbidden_patterns import forbidden_hits

    line = knowledge_gap_customer_line("Aktien", "40.0 %")
    assert line == ("Die Strategie enthält Aktien (40.0 %). Kenntnisse oder eine Aufklärung zu "
                    "dieser Anlageklasse sind nicht dokumentiert.")
    assert forbidden_hits(line) == []
    assert forbidden_hits("Kunde über Aktien informieren und dokumentieren")
    assert forbidden_hits("Anteil in der SAA 40 %")


# ---------------------------------------------------------------- P3


def test_contract_pdf_without_document_id_never_takes_another_document(foundation):
    from routers.pdf_reports import _build_vertrag_data

    world = foundation
    s, m, adv = world["s"], world["m"], world["adv"]
    _doc(s, m, adv, doc_type="Sonstiges")  # juengstes Dokument, kein Vertrag
    data = _build_vertrag_data(m, None, s)
    assert data.document_type in ("Beratungsvertrag", "Anlagestrategie")
    assert "Test Sonstiges" not in data.document_title
    assert "vereinbart" not in data.praeambel


def test_customer_language_for_internal_labels():
    from core.customer_terms import (
        IC_UNRELEASED_CUSTOMER_TEXT, IC_UNRELEASED_FOOTER, ab_policy_customer_label, customer_decision_footer_label,
        customer_notice_text, customer_risk_free_source,
    )
    from tests.customer_pdf_forbidden_patterns import forbidden_hits

    footer = customer_decision_footer_label({"envelope_hash": "a" * 64, "fassung": 1,
                                             "ic_release_status": "UNRELEASED"})
    assert IC_UNRELEASED_CUSTOMER_TEXT in footer and "IC" not in footer.replace("Fassung", "")
    assert customer_notice_text(f"Hinweis: {IC_UNRELEASED_FOOTER}.") == f"Hinweis: {IC_UNRELEASED_CUSTOMER_TEXT}."
    source = customer_risk_free_source("Liquiditätsrendite der Kapitalmarktannahmen «Ares V1 Hausmeinung» (CH)")
    assert source == "Liquiditätsrendite der Kapitalmarktannahmen"
    assert ab_policy_customer_label(1, False) == "Anlagemodell, Fassung 1 (Vergleich)"
    assert ab_policy_customer_label("x", True) == "Anlagemodell (aktuell)"
    for value in (footer, source, ab_policy_customer_label(2, True)):
        assert forbidden_hits(value) == [], (value, forbidden_hits(value))
    assert forbidden_hits("Vorlagewerte – nicht IC-freigegeben")
    assert forbidden_hits("Ares V1 Standard v1 (Vergleich)")



def test_earliest_signature_across_document_and_onsite_evidence(world):
    """M2 (A1182b): die frueheste Unterschrift gilt -- auch zwischen Dokument und
    Vor-Ort-Nachweis (MIN ueber beide Quellen, nicht MAX)."""
    from services.recommendation_release_gate import contract_concluded_at, contract_concluded_for

    s, m, adv = world["s"], world["m"], world["adv"]
    contract = _doc(s, m, adv, client=1, at=T2)
    _onsite(s, m, contract, role="client", at=T1)
    assert contract_concluded_for(s, m.id) == T1
    assert contract_concluded_at(s, m.id) == T1


def test_signature_unit_takes_the_heading_along():
    """P2-3: Ueberschrift, letzter Absatz und Unterschriftsblock sind eine Einheit;
    ein Seitenumbruch davor bleibt draussen."""
    from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Spacer

    from services.pdf.components.unterschrift import append_signature_block, is_heading
    from services.pdf.styles import heading_style, make_paragraph_styles

    styles = make_paragraph_styles()
    intro = Paragraph("Einleitung", styles["body"])
    head = Paragraph("PORTFOLIOAUSRICHTUNG", styles["section_title"])
    para = Paragraph("Letzter Absatz.", styles["body"])
    block = Spacer(1, 1)
    story = [intro, head, Spacer(1, 2), para, Spacer(1, 4)]
    append_signature_block(story, [block])
    assert story[0] is intro and isinstance(story[-1], KeepTogether) and len(story) == 2
    unit = story[-1]._content
    assert unit[0] is head and unit[2] is para and unit[-1] is block
    assert is_heading(head) and is_heading(Paragraph("X", heading_style())) and not is_heading(para)
    broken = [head, PageBreak()]
    append_signature_block(broken, [block])
    assert broken[0] is head and isinstance(broken[1], PageBreak) and isinstance(broken[2], KeepTogether)


def test_customer_term_maps_the_release_note_in_every_customer_pdf_sink():
    """P3-6: alle Escape-Senken der Kunden-PDFs laufen ueber customer_term."""
    from core.customer_terms import IC_UNRELEASED_CUSTOMER_TEXT, IC_UNRELEASED_FOOTER, customer_term
    from services.pdf.components.header import _esc

    text = f"Stressszenarien: {IC_UNRELEASED_FOOTER}."
    assert customer_term(text) == f"Stressszenarien: {IC_UNRELEASED_CUSTOMER_TEXT}."
    assert IC_UNRELEASED_FOOTER not in _esc(text)


@pytest.mark.parametrize("sample", [
    "der verein\u00adbarten Strategie",           # weiches Trennzeichen
    "der verein- barten Strategie",              # Zeilenende-Trennung
    "DER VEREINBARTEN STRATEGIE",                # Grossschrift
    r"der \u0076ereinbarten Strategie",         # \uXXXX im Text
    "der vere&#105;nbarten Strategie",           # HTML-Entity
    "ｖｅｒｅｉｎｂａｒｔ",                        # NFKC (Vollbreite)
    "Vereinbarte Bandbreite",                    # Spaltenkopf (vorher Ausnahme)
    "wie mit Ihnen abgemacht",
    "die mit Ihnen festgelegte Strategie",
    "gemeinsam bestimmte Strategie",
    "massgebend ist Ihr Vertrag",
])
def test_guard_catches_every_spelling_of_a_contract_claim(sample):
    from tests.customer_pdf_forbidden_patterns import contract_claim_hits

    assert contract_claim_hits(sample), sample


@pytest.mark.parametrize("sample,hit", [
    ("Seite 3 Dokument-Nr. 806f34c82be3 Erzeugt: 31.12.2026 09:00", False),
    ("Seite 3 Dokument-Nr. 806f34c82be3 Beratungsentscheid: 3f1c2b9a0d4e · Fassung 1", False),
    ("Seite 3 Dokument-Nr. 806f34c82be3 Vorlagewerte, vom Anlagekomitee noch nicht freigegeben", False),
    ("Dokument-Nr. deadbeef0001 irgendwo", True),           # nicht an der festen Stelle
    ("Dokument-Nr. 806f34c82be3a1 Erzeugt: 31.12.2026", True),  # falsche Laenge
    ("Prüfwert 3f1c2b9a0d4e", True),
    ("Beratungsentscheid: 3f1c2b9a0d4e", True),               # ohne Fassung
    ("Wir legen mit Ihnen fest, wie Ihr Vermögen aufgeteilt wird.", False),
    ("Bitte beachten Sie die Risiken.", False),
    ("Kenntnisse zu Aktien informieren und dokumentieren", True),
    ("Kapitalmarktannahmen «Ares V1 Hausmeinung»", True),
    ("MAX. DRAWDOWN MODELL", True),
])
def test_guard_references_are_bound_to_place_and_length(sample, hit):
    from tests.customer_pdf_forbidden_patterns import contract_claim_hits, forbidden_hits

    assert bool(forbidden_hits(sample) or contract_claim_hits(sample)) is hit, (
        sample, forbidden_hits(sample), contract_claim_hits(sample))


def test_guard_exceptions_are_pinned_to_their_wording():
    from tests.customer_pdf_forbidden_patterns import GUARD_EXCEPTIONS, _phrase_hash, contract_claim_hits

    for _name, phrase, pin, why in GUARD_EXCEPTIONS:
        assert _phrase_hash(phrase) == pin and why
    # Ausnahme gilt nur innerhalb des Wortlauts, nicht fuer eine andere Fundstelle im selben Text.
    assert contract_claim_hits("Noch nicht vereinbart.") == []
    assert contract_claim_hits("Noch nicht vereinbart. Die vereinbarte Strategie gilt.")


@pytest.mark.parametrize("bps", [0, 1, 2232, 10000, -2232])
def test_max_loss_has_one_format_in_every_customer_pdf(bps):
    """P3-4: Depot-Check und Anlagestrategie zeigen den maximalen Verlust gleich
    («−» U+2212, zwei Stellen, eine Rundung)."""
    from services.pdf.components.depotcheck_soll import _fmt_negative_bps
    from services.pdf.components.risiko_metriken import loss_pct_text

    assert _fmt_negative_bps(bps) == loss_pct_text(abs(bps))
    assert "-" not in _fmt_negative_bps(bps)


def test_individual_bands_use_the_customer_asset_class_name():
    """G5 (pk69e): «Individuelle Bandbreiten» zeigte den Datenschluessel
    «equities: Min 76.0 % / Max 85.0 %» im Kunden-PDF."""
    from services.pdf.documents.anlagestrategie import _make_preferences_section
    from services.pdf.styles import make_paragraph_styles

    flow = _make_preferences_section(
        {"bands": {"equities": {"min_bps": 7600, "max_bps": 8500}}}, make_paragraph_styles())
    text = " ".join(
        str(getattr(cell, "text", cell))
        for f in flow for row in (getattr(f, "_cellvalues", None) or []) for cell in row)
    assert "Aktien: Min 76.0 % / Max 85.0 %" in text, text
    assert "equities" not in text
