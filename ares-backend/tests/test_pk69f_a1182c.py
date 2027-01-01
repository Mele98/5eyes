"""pk69f: Bedingungen der Pruefung A1182c (H-374) zu PR #1182.

P1-1  Vertrags-PDF ist immer ein Vertrag (je Mandatstyp), ohne erfassten
      Vertrag ein Entwurf; fremder ``document_id`` -> 409; Unterschriftsfelder
      nur auf der archivierten Fassung. Echte DB-Zeilen.
P2-1  Waechter: Silbentrennung (weicher Trennstrich am Zeilenende, Grossschrift,
      U+2010/U+2011), Synonyme; «gemäss Vereinbarung» an den Zustand gebunden.
P2-5  Beratungsentscheid: Zielbetraege S. 3 und S. 4 auf der Strategiebasis.
P2-6  Unterschriftsformel je Dokument- und Mandatstyp.
P3    Zuercher Kalendertag, Verlustformat im Bericht, Bandbreiten-Bestaetigung,
      Kundeninformation vorvertraglich, Kommentare, Hinweisgroessen.
"""
from __future__ import annotations

import json
import re
from io import BytesIO
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _request, _seed, _snapshot_and_analysis, session_factory  # noqa: F401,E501
from tests.test_pk69_customer_pdf_layout import _legal


def _flat(pdf: bytes) -> str:
    from pypdf import PdfReader

    return " ".join(" ".join((p.extract_text() or "") for p in PdfReader(BytesIO(pdf)).pages).split())


def _pages(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages]


@pytest.fixture()
def mandate(session_factory):  # noqa: F811
    """Bestaetigtes KYC, Rechtsangaben und freigegebene Vertragsvorlage; KEIN
    Beratungsvertrag erfasst."""
    s = session_factory()
    m, adv = _seed(s, HOLD_A, EXT_A[:3])
    _snapshot_and_analysis(s, m, adv)
    _legal(s, m)
    yield {"s": s, "m": m, "adv": adv}
    s.close()


def _contracts(s, m) -> list[tuple]:
    return s.execute(text("SELECT id, title, signed_by_client FROM contract_documents WHERE mandate_id = :m "
                          "AND document_type = 'Beratungsvertrag' AND deleted_at IS NULL"), {"m": m.id}).fetchall()


def _vertrag(w, document_id=None):
    from routers.pdf_reports import get_vertrag_pdf

    return get_vertrag_pdf(w["m"].id, document_id=document_id, db=w["s"], current_user=w["adv"])


def _set_type(w, mandate_type):
    w["s"].execute(text("UPDATE mandates SET mandate_type = :t WHERE id = :m"), {"t": mandate_type, "m": w["m"].id})
    w["s"].commit()
    w["s"].refresh(w["m"])


def _stored_contract(w, *, content=None, title="Beratungsvertrag", doc_type="Beratungsvertrag") -> str:
    from database import new_uuid
    from models.review import ContractDocument

    doc_id = new_uuid()
    created = "2026-12-20T09:00:00.000Z"
    w["s"].add(ContractDocument(
        id=doc_id, mandate_id=w["m"].id, document_type=doc_type, title=title, status="Entwurf",
        content_json=json.dumps(content) if content is not None else None, created_by=w["adv"].id,
        created_at=created, updated_at=created))
    w["s"].commit()
    return doc_id


# ------------------------------------------------------------------ P1-1
def test_contract_pdf_without_contract_is_an_advisory_contract_draft(mandate):
    """Ohne Beratungsvertrag: kein «Anlagestrategie»-Titel, kein Strategietext,
    Entwurf ueber Vorlage/Entwurfsgrund, keine Unterschriftsfelder, kein Archiv."""
    before = _contracts(mandate["s"], mandate["m"])
    response = _vertrag(mandate)
    body = _flat(response.body)
    assert "Anlageberatungsvertrag" in body
    assert "Anlagestrategie" not in body.split("PRÄAMBEL")[0], body[:400]
    assert "Dokument-Typ" not in body
    assert "beschreibt dieses Dokument die individuelle Anlagestrategie" not in body
    assert "Diese Empfehlung basiert" not in body
    assert "VERTRAGSGEGENSTAND" in body and "VERTRAGSBESTIMMUNGEN" in body  # Vorlage angewendet
    assert response.headers["X-Ares-Draft"] == "vertragsvorlage"
    assert "CONTRACT_PLACE_MISSING" in response.headers["X-Ares-Draft-Reasons"]
    assert "Nicht zur Unterzeichnung" in body and "Ort, Datum / Klient/in" not in body
    assert "X-Ares-Contract-Document-Id" not in response.headers
    assert _contracts(mandate["s"], mandate["m"]) == before  # nichts archiviert


def test_discretionary_contract_never_shifts_implementation_to_the_client(mandate):
    _set_type(mandate, "Vermögensverwaltung")
    body = _flat(_vertrag(mandate).body)
    assert "Vermögensverwaltungsvertrag" in body
    assert "eigenverantwortlich" not in body and "Vermögensberatung" not in body
    assert "nach eigenem Ermessen" in body


def test_contract_pdf_refuses_a_document_of_another_type(mandate):
    from fastapi import HTTPException

    for doc_type in ("Anlagestrategie", "Kundeninformation", "Kostenausweis"):
        other = _stored_contract(mandate, doc_type=doc_type, title=f"Test {doc_type}")
        with pytest.raises(HTTPException) as exc:
            _vertrag(mandate, document_id=other)
        assert exc.value.status_code == 409, doc_type
    strategy = other
    with pytest.raises(HTTPException) as exc:
        _vertrag(mandate, document_id=strategy)
    assert exc.value.status_code == 409
    assert exc.value.detail["reason_code"] == "CONTRACT_DOCUMENT_TYPE_MISMATCH"
    with pytest.raises(HTTPException) as missing:
        _vertrag(mandate, document_id="gibt-es-nicht")
    assert missing.value.status_code == 404


def test_stored_contract_without_own_texts_inherits_contract_texts_not_strategy(mandate):
    """Zustand 3 von A1182c: ein Beratungsvertrag ohne content_json erbte die
    Strategie-Praeambel und «Diese Empfehlung …»."""
    from core.customer_terms import contract_default_texts

    _stored_contract(mandate)
    body = _flat(_vertrag(mandate).body)
    _title, preamble, liability = contract_default_texts("Anlageberatung")
    assert preamble[:60] in body and liability[:60] in body
    assert "beschreibt dieses Dokument die individuelle Anlagestrategie" not in body
    assert "Diese Empfehlung" not in body


def test_signature_fields_only_on_the_archived_contract(mandate):
    """Fachentscheid: ein Vertrags-PDF mit Unterschriftslinien wird archiviert
    (Grundlage der Signatur); jede andere Fassung ist Entwurf."""
    from tests.client_onboarding_fixture import confirm_test_kyc

    confirm_test_kyc(mandate["s"], mandate["m"].client_id, actor_id=mandate["adv"].id)
    mandate["s"].commit()
    _stored_contract(mandate, content={"place": "Zürich", "vereinbarungs_datum": "2026-12-20"})
    response = _vertrag(mandate)
    body = _flat(response.body)
    assert "Ort, Datum / Klient/in" in body and "Nicht zur Unterzeichnung" not in body
    archived = response.headers["X-Ares-Contract-Document-Id"]
    row = mandate["s"].execute(text(
        "SELECT document_type, pdf_base64 IS NOT NULL, checksum_sha256 FROM contract_documents WHERE id = :d"),
        {"d": archived}).one()
    assert row[0] == "Beratungsvertrag" and row[1] and row[2]
    # Formel des Vertrags (P2-6), nicht die der Anlagestrategie.
    assert "schliesse ihn ab" in body and "die vorliegende Anlagestrategie besprochen" not in body


def test_contract_texts_per_mandate_type_carry_no_claim_of_conclusion():
    from core.customer_terms import contract_default_texts
    from tests.customer_pdf_forbidden_patterns import forbidden_hits

    titles = set()
    for mandate_type in ("Vermögensverwaltung", "Anlageberatung", "Finanzplanung", None):
        title, preamble, liability = contract_default_texts(mandate_type)
        titles.add(title)
        assert "Anlagestrategie" not in title and "eigenverantwortlich" not in preamble + liability
        assert forbidden_hits(f"{title} {preamble} {liability}") == []
    assert len(titles) == 3
    assert "eigenverantwortlich" not in " ".join(contract_default_texts("Vermögensverwaltung"))


# ------------------------------------------------------------------ P2-1
@pytest.mark.parametrize("sample", [
    "die verein\u00ad\nbarten Bandbreiten", "die verein\u00ad \nbarten Strategie",
    "MIT IHNEN VEREIN-\nBARTEN", "VEREIN-\nBARTEN", "die verein\u2010\nbarten Strategie",
    "die verein\u2011\nbarten Strategie", "Sie haben der Strategie zugestimmt.", "Sie stimmen der Strategie zu",
    "die vertraglich festgehaltene Strategie", "vertragsgemäss", "gemäss Vereinbarung",
    "vereinbarungsgemäss", "nach Ihrem Vertrag", "gemäss Ihrem Vertrag", "laut Vertrag mit Ihnen",
    "Gemäss unserem Vertrag", "Der Vertrag ist abgeschlossen.", "die von Ihnen genehmigte Strategie",
    "die akzeptierte Strategie", "die unterzeichnete Strategie", "mit Ihnen beschlossene Strategie",
    "die mit Ihnen fixierte Strategie", "die zugesagte Strategie", "die mit Ihnen getroffene Abmachung",
])
def test_guard_catches_hyphenation_and_synonyms(sample):
    from tests.customer_pdf_forbidden_patterns import contract_claim_hits

    assert contract_claim_hits(sample), sample


@pytest.mark.parametrize("neutral", [
    "richtet sich nach dem Vertrag, sobald er abgeschlossen ist",
    "Unsere Haftung richtet sich nach den gesetzlichen Bestimmungen und, sobald er abgeschlossen ist, "
    "nach dem Vertrag mit Ihnen.",
    "massgebend ist der Vertrag, sobald er abgeschlossen ist",
    "Die Gewichte der Anlageklassen ändern wir nicht ohne Ihre Zustimmung.",
    "Die Haftung richtet sich nach diesem Vertrag und den gesetzlichen Bestimmungen.",
    "Der Anlageberater bestätigt, die Strategie besprochen und dokumentiert zu haben.",
    "Gebühr gemäss Firmenvorgabe", "Herkunft nicht dokumentiert", "Ein- und Auszahlungen",
    "Sub-\nAnlageklassen", "Bitte beachten Sie die Risiken.",
])
def test_guard_leaves_the_neutral_sentences(neutral):
    from tests.customer_pdf_forbidden_patterns import contract_claim_hits, forbidden_hits

    assert contract_claim_hits(neutral) == [] and forbidden_hits(neutral) == [], neutral


def test_per_agreement_wording_is_bound_to_the_client_evidence_state():
    """Kollision mit #1197: «gemäss Vereinbarung» ist im Zustand «nur Berater»
    gesperrt und mit Kundenunterschrift zulaessig -- nie pauschal verboten."""
    from tests.customer_pdf_forbidden_patterns import (
        CONTRACT_STATE_ADVISOR_ONLY, CONTRACT_STATE_BEFORE_CONTRACT, CONTRACT_STATE_CLIENT_SIGNED,
        contract_claim_hits, forbidden_hits,
    )

    phrase = "Mandatsgebühr gemäss Vereinbarung (Mandat)"
    assert contract_claim_hits(phrase, state=CONTRACT_STATE_ADVISOR_ONLY)
    assert contract_claim_hits(phrase, state=CONTRACT_STATE_BEFORE_CONTRACT)
    assert contract_claim_hits(phrase, state=CONTRACT_STATE_CLIENT_SIGNED) == []
    assert forbidden_hits(phrase) == []
    with pytest.raises(ValueError):
        contract_claim_hits(phrase, state="irgendwas")


@pytest.mark.parametrize("sample", [
    "Bitte im Review-Tab erfassen", "CONTRACT_PLACE_MISSING", "Datum 2026\u201112\u201131",
])
def test_guard_catches_instructions_codes_and_dates_in_every_spelling(sample):
    from tests.customer_pdf_forbidden_patterns import forbidden_hits

    assert forbidden_hits(sample), sample


# ------------------------------------------------------------------ P2-5
def _signoff_data(**kw):
    from services.pdf.base import ContractSignoffData

    base = dict(
        mandate_number="M-1", advisory_wealth_rappen=500_000_00,
        target_allocation_bps={"equities": 7418, "bonds": 1018, "real_estate": 1000, "alternatives": 300,
                               "liquidity": 264},
        bucket_bands_bps={"equities": (6500, 8000)},
        strategy_base_rappen=388_978_00, external_reserve_rappen=111_022_00,
    )
    base.update(kw)
    return ContractSignoffData(**base)


def test_signoff_target_amounts_use_the_strategy_base():
    """A1182c P2-5: S. 3 rechnete auf dem Beratungsvermoegen (Liquiditaet CHF
    12'900), S. 4 auf der Strategiebasis (CHF 10'036). Jetzt eine Basis:
    Klassen summieren auf die Strategiebasis, Basis + Reserve = Beratungsvermoegen."""
    from fractions import Fraction

    from services.pdf.documents.contract_signoff import signoff_allocation_amounts

    amounts, base, reserve, advisory = signoff_allocation_amounts(_signoff_data())
    assert (base, reserve, advisory) == (388_978_00, 111_022_00, 500_000_00)
    assert sum(amounts.values()) == base and base + reserve == advisory
    # Orakel: Liquiditaet 2.64 % von 388'978 = 10'269.0 (ganze Franken, Largest Remainder)
    exact = Fraction(388_978 * 264, 10000)
    assert abs(amounts["liquidity"] // 100 - exact) < 1 and amounts["liquidity"] != int(500_000 * 264 / 10000) * 100


def test_signoff_sub_classes_sum_to_the_class_amount():
    from routers.pdf_reports import _signoff_sub_allocations

    bucket_amounts = {"equities": 288_544_00, "liquidity": 10_269_00}
    products = [  # Produktbetraege auf dem Beratungsvermoegen (alte Basis) -- duerfen nicht durchschlagen
        {"asset_class": "Aktien", "sub_asset_class": "Aktien Schweiz", "target_weight_bps": 4000,
         "target_amount_rappen": 200_000_00},
        {"asset_class": "Aktien", "sub_asset_class": "Aktien Welt", "target_weight_bps": 3418,
         "target_amount_rappen": 170_900_00},
        {"asset_class": "Liquidität", "sub_asset_class": "Geldmarkt CHF", "target_weight_bps": 264,
         "target_amount_rappen": 13_200_00},
    ]
    rows = _signoff_sub_allocations(products, bucket_amounts)
    by_class: dict[str, int] = {}
    for row in rows:
        by_class[row["asset_class"]] = by_class.get(row["asset_class"], 0) + row["amount_rappen"]
    assert by_class == {"Aktien": 288_544_00, "Liquidität": 10_269_00}


def test_signoff_page_three_and_four_show_the_same_number_for_the_same_term():
    """Gleicher Begriff, gleiche Zahl: Liquiditaet S. 3 = Summe der Liquiditaets-
    Subklassen S. 4; die Ueberleitung nennt Strategiebasis, Reserve und Total."""
    from core.customer_terms import (
        ADVISORY_WEALTH_LABEL, BRIDGE_RESERVE_LABEL, BRIDGE_STRATEGY_BASE_LABEL, TARGET_AMOUNT_STRATEGY_BASE_COLUMN,
    )
    from routers.pdf_reports import _signoff_sub_allocations
    from services.pdf.base import PDFContext
    from services.pdf.documents.contract_signoff import signoff_allocation_amounts
    from services.pdf.reportlab_renderer import ReportLabRenderer

    data = _signoff_data()
    amounts, *_rest = signoff_allocation_amounts(data)
    subs = _signoff_sub_allocations([
        {"asset_class": "Liquidität", "sub_asset_class": "Geldmarkt CHF", "target_weight_bps": 264,
         "target_amount_rappen": 13_200_00},
    ], amounts)
    import dataclasses
    from datetime import date

    data = dataclasses.replace(data, sub_allocations=subs)
    ctx = PDFContext(mandate_name="Test", advisor_name="Test", report_date=date(2027, 1, 2))
    pages = _pages(ReportLabRenderer().render_contract_signoff(ctx, data))
    page3 = next(p for p in pages if TARGET_AMOUNT_STRATEGY_BASE_COLUMN in p)
    page4 = next(p for p in pages if "Geldmarkt CHF" in p)
    liq = f"CHF {amounts['liquidity'] // 100:,}".replace(",", "'")
    assert liq in page3 and liq in page4, (liq, page3[:600], page4[:400])
    for label, value in ((BRIDGE_STRATEGY_BASE_LABEL, "388'978"), (BRIDGE_RESERVE_LABEL, "111'022"),
                         (ADVISORY_WEALTH_LABEL, "500'000")):
        assert re.search(re.escape(label) + r".{0,40}" + value, page3), (label, page3[:900])
    assert "CHF 12'900" not in page3


def test_signoff_has_no_headless_filler_page_with_deviation_and_many_sub_classes():
    """pk69f (G5, Persona «Band»): Bandbreiten-Abweichung steht auf einer Seite
    mit Kopf (vorher allein und ohne Kopf auf S. 4), und die Portfolioausrichtung
    bleibt bei elf Subklassen auf der Subklassen-Seite (vorher S. 6 ohne Kopf)."""
    import dataclasses
    from datetime import date

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    subs = [{"asset_class": cls, "sub_asset_class": f"{cls} {i}", "products": 1, "weight_bps": 900,
             "amount_rappen": 45_000_00} for i, cls in enumerate(["Aktien"] * 5 + ["Obligationen"] * 3
                                                                + ["Immobilien"] * 2 + ["Liquidität"])]
    data = _signoff_data(
        band_house_deviations=[{"bucket": "equities", "band": [7600, 8500], "house": [6000, 7500]}],
        band_house_profile="Wachstumsorientiert", band_deviation_reason="Bewusst hoehere Aktienquote.",
        portfolio_orientation="Dokumentierte Präferenzen: Heimmarkt Schweiz bevorzugt; Nur Fonds/ETFs; "
                              "Obligationen guter Bonität; Aktien mit Schweiz-Schwerpunkt; Aktien grosser Unternehmen.",
    )
    data = dataclasses.replace(data, sub_allocations=subs)
    ctx = PDFContext(mandate_name="Test", advisor_name="Test", report_date=date(2027, 1, 2))
    pages = _pages(ReportLabRenderer().render_contract_signoff(ctx, data))
    for marker in ("Abweichung vom Eignungsrahmen des Risikoprofils", "PORTFOLIOAUSRICHTUNG"):
        page = next(p for p in pages if marker in p.upper() or marker in p)
        assert "KUNDENDOSSIER" in page, (marker, page[:300])
    orientation = next(p for p in pages if "PORTFOLIOAUSRICHTUNG" in p.upper())
    assert "Subanlageklassen und Ausrichtung" in orientation


# ------------------------------------------------------------------ P2-6
@pytest.mark.parametrize("document", ["vertrag", "strategie", "protokoll", "bericht", "risikoprofil"])
@pytest.mark.parametrize("mandate_type,role", [("Vermögensverwaltung", "Vermögensverwalter"),
                                               ("Anlageberatung", "Anlageberater")])
def test_signature_formula_per_document_and_mandate_type(document, mandate_type, role):
    from services.pdf.components.unterschrift import make_signature_block

    block = make_signature_block(SimpleNamespace(watermark_mode="none", mandate_type=mandate_type),
                                 document=document)
    plain = " ".join(_plain(block).split())
    assert f"Ort, Datum / {role}" in plain and f"Der {role} " in plain
    other = "Anlageberater" if role == "Vermögensverwalter" else "Vermögensverwalter"
    assert other not in plain
    if document != "strategie":
        assert "die vorliegende Anlagestrategie" not in plain


def test_signature_formulas_differ_per_document_and_come_from_customer_terms():
    from core import customer_terms as ct

    clients = {ct.signature_texts(d, "Anlageberatung")[0] for d in ct.SIGNATURE_DOCUMENTS}
    assert len(clients) == len(ct.SIGNATURE_DOCUMENTS)
    with pytest.raises(ValueError):
        ct.signature_texts("unbekannt", None)


def _plain(flowables) -> str:
    out = []
    for f in flowables:
        if hasattr(f, "getPlainText"):
            out.append(f.getPlainText())
        for row in getattr(f, "_cellvalues", []) or []:
            for cell in row:
                out.append(_plain(cell if isinstance(cell, list) else [cell]))
        if hasattr(f, "_content"):
            out.append(_plain(f._content))
    return " ".join(out)


# ------------------------------------------------------------------ P3
@pytest.mark.parametrize("raw,expected", [
    ("2026-12-31T23:30:00Z", "01.01.2027"), ("2026-12-31T22:59:59.000Z", "31.12.2026"),
    ("2026-06-30T22:00:00Z", "01.07.2026"), ("2026-06-30T21:59:59Z", "30.06.2026"),
    ("2026-12-31", "31.12.2026"), ("2026-12-31 23:30:00", "01.01.2027"), ("2027-01-02T00:30:00+01:00", "02.01.2027"),
])
def test_swiss_date_text_counts_the_zurich_calendar_day(raw, expected):
    from core.customer_terms import protocol_cost_disclosure_line, swiss_date_text

    assert swiss_date_text(raw) == expected
    assert expected in protocol_cost_disclosure_line(raw)


def test_swiss_date_text_matches_the_zurich_zone_around_every_switch():
    """P3-4: die reine Arithmetik des Blatts (ohne Zeitzonen-Bibliothek) gibt
    fuer jede Viertelstunde um die Umstellungen 2026-2028 und um Jahres-/
    Monatsenden denselben Kalendertag wie Europe/Zurich (zoneinfo)."""
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    from core.customer_terms import swiss_date_text

    zone = ZoneInfo("Europe/Zurich")
    starts = [datetime(y, m, d, tzinfo=timezone.utc) for y in (2026, 2027, 2028)
              for (m, d) in ((3, 24), (10, 23), (12, 30), (2, 27))]
    checked = 0
    for start in starts:
        for step in range(0, 10 * 96):
            at = start + timedelta(minutes=15 * step)
            expected = at.astimezone(zone).strftime("%d.%m.%Y")
            for raw in (at.strftime("%Y-%m-%dT%H:%M:%S.000Z"), at.strftime("%Y-%m-%d %H:%M:%S"),
                        at.astimezone(timezone(timedelta(hours=-5))).isoformat()):
                assert swiss_date_text(raw) == expected, raw
                checked += 1
    assert checked > 30000


def test_report_losses_use_one_format():
    """P3-7: Beratungsbericht wie Anlagestrategie/Depot-Check «−x.xx %»."""
    from services.pdf.components.risiko_metriken import loss_pct_text
    from services.pdf.documents.advisory_report import _build_key_metrics_row, make_advisory_styles

    row = _build_key_metrics_row({"max_drawdown_bps": 1282, "var_95_bps": 2518, "exp_return_bps": 500},
                                 make_advisory_styles())
    plain = _plain([row])
    assert "\u221212.82 %" in plain and "\u221225.18 %" in plain, plain
    assert loss_pct_text(2518) == "\u221225.18 %"
    from services.pdf.documents.advisory_report import _loss_text

    for bps in (None, 0, 1, 5, 1282, -1282, 2518, 10000):
        expected = loss_pct_text(None if bps is None else abs(bps))
        assert _loss_text(bps) == expected, bps


def test_band_deviation_acknowledgement_follows_the_evidence():
    from core.customer_terms import band_deviation_acknowledgement
    from tests.customer_pdf_forbidden_patterns import contract_claim_hits

    assert contract_claim_hits(band_deviation_acknowledgement(False)) == []
    assert "vereinbarte" in band_deviation_acknowledgement(True)


def test_pre_contract_texts_name_no_agreed_service():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "services/pdf/documents/vertrag.py").read_text(encoding="utf-8")
    assert "Vereinbarte Dienstleistung" not in source
    pdf_sources = [p.read_text(encoding="utf-8") for p in (Path(__file__).resolve().parents[1] / "services/pdf")
                   .rglob("*.py")]
    assert not any("contract_concluded_at" in src for src in pdf_sources)


def test_customer_hints_are_at_least_nine_points():
    from services.pdf.components import kostenausweis
    from services.pdf.components.advisory_palette import make_advisory_styles

    styles = make_advisory_styles()
    assert kostenausweis._hint_style(styles).fontSize >= 9
    from services.pdf.components.eignungspruefung import _para_a, _para_q

    assert _para_q().fontSize >= 9 and _para_a().fontSize >= 9


# ------------------------------------------------------------------ P3-1 / P3-3 (eine Nachweisregel)
def _archived(w, *, doc_type="Beratungsvertrag", client=True, supersedes=None, status="Unterzeichnet",
              pdf=b"%PDF-1.4 pk69f archiviert", checksum=None, version=1) -> str:
    """Echte Vertragszeile mit archivierten Bytes (sha256 = Pruefwert), vom
    Kunden per E-Signing unterschrieben, wenn ``client``."""
    import base64
    import hashlib

    from database import new_uuid
    from models.review import ContractDocument

    doc_id = new_uuid()
    at = "2026-12-20T09:00:00.000Z"
    # pk69h (A1182e P2-3): ein Vertrag zaehlt nur fuer den aktuellen Mandatstyp
    # (gespeichert wie bei jeder Archivfassung).
    content = json.dumps({"mandate_type": w["m"].mandate_type}) if doc_type == "Beratungsvertrag" else None
    w["s"].add(ContractDocument(
        id=doc_id, mandate_id=w["m"].id, document_type=doc_type, title=doc_type, status=status, content_json=content,
        created_by=w["adv"].id, created_at=at, updated_at=at, supersedes_id=supersedes, version=version,
        pdf_base64=base64.b64encode(pdf).decode(), checksum_sha256=checksum or hashlib.sha256(pdf).hexdigest(),
        signed_by_client=1 if client else 0, signature_client_signed_at=at if client else None,
        signature_client_document_sha256=(checksum or hashlib.sha256(pdf).hexdigest()) if client else None,
        signed_by_advisor=1, signed_at=at))
    w["s"].commit()
    return doc_id


def _retire(w, doc_id):
    w["s"].execute(text("UPDATE contract_documents SET deleted_at = '2026-12-20T10:00:00.000Z' WHERE id = :d"),
                   {"d": doc_id})
    w["s"].commit()


def _concluded(w):
    from services.recommendation_release_gate import contract_concluded_for

    return contract_concluded_for(w["s"], w["m"].id)


def test_superseded_contract_is_no_evidence(mandate):
    """P3-1: Vertrag v1 vom Kunden unterschrieben, v2 ersetzt ihn (noch ohne
    Kundenunterschrift) -> kein abgeschlossener Vertrag mehr."""
    v1 = _archived(mandate)
    assert _concluded(mandate) == "2026-12-20T09:00:00.000Z"
    _archived(mandate, client=False, status="Entwurf", supersedes=v1, pdf=b"%PDF-1.4 v2", version=2)
    assert _concluded(mandate) is None


def test_contract_evidence_needs_finished_signing_and_intact_bytes(mandate):
    """P3-1: offenes E-Signing, falsche Bytes oder Berater-Unterschrift allein
    sind kein Kundennachweis; der vollstaendige Nachweis zaehlt."""
    # pk69h (A1182e P3-2): je Fall genau ein Kopf (mehrere Koepfe zaehlen nie).
    for kw in ({"status": "Entwurf"}, {"checksum": "0" * 64, "pdf": b"%PDF-1.4 anders"},
               {"client": False, "pdf": b"%PDF-1.4 nur Berater"}):
        doc = _archived(mandate, **kw)
        assert _concluded(mandate) is None, kw
        _retire(mandate, doc)
    _archived(mandate, pdf=b"%PDF-1.4 echt")
    assert _concluded(mandate) is not None


def _onsite(w, doc_id, *, checksum, identity="verified", id_valid=1, version=1, role="client"):
    from database import new_uuid
    from models.onsite_signature import OnsiteSignatureEvidence
    from services.recommendation_release_gate import mandate_tenant_id

    row = OnsiteSignatureEvidence()
    for column in OnsiteSignatureEvidence.__table__.columns:
        if not column.nullable and column.default is None and column.server_default is None:
            setattr(row, column.name, 0 if str(column.type).upper().startswith(("INT", "BIGINT")) else "x")
    row.id, row.transaction_id, row.mandate_id, row.client_id = new_uuid(), new_uuid(), w["m"].id, w["m"].client_id
    row.document_id, row.document_type, row.signer_role = doc_id, "Beratungsvertrag", role
    row.signed_at = "2026-12-21T10:00:00.000Z"
    row.final_document_hash = row.displayed_document_hash = checksum
    row.document_version, row.identity_check_result, row.id_document_valid = version, identity, id_valid
    row.advisor_id = w["adv"].id
    row.tenant_id = mandate_tenant_id(w["s"], w["m"])
    w["s"].add(row)
    w["s"].commit()


def test_onsite_evidence_binds_hash_identity_role_and_version(mandate):
    """P3-1: Vor-Ort-Nachweis nur mit Kundenrolle, Pruefwert des Dokuments,
    geprueftem Ausweis und aktueller Fassung."""
    import hashlib

    pdf = b"%PDF-1.4 vor Ort"
    checksum = hashlib.sha256(pdf).hexdigest()
    doc = _archived(mandate, client=False, status="Entwurf", pdf=pdf)
    _onsite(mandate, doc, checksum="f" * 64)
    _onsite(mandate, doc, checksum=checksum, identity="failed")
    _onsite(mandate, doc, checksum=checksum, id_valid=0)
    _onsite(mandate, doc, checksum=checksum, version=2)
    _onsite(mandate, doc, checksum=checksum, role="advisor")
    assert _concluded(mandate) is None
    _onsite(mandate, doc, checksum=checksum)
    assert _concluded(mandate) == "2026-12-21T10:00:00.000Z"


def test_release_gate_holds_no_own_copy_of_the_evidence_rule():
    """P3-3: contract_concluded_for/strategy_agreed_for lesen die eine Regel
    (core.client_signature_proof); keine eigene SQL-Kopie im Gate; die
    Strategie-Bindung verlangt render_hash = Pruefwert."""
    import inspect

    import core.client_signature_proof as proof
    import services.recommendation_release_gate as gate

    source = inspect.getsource(gate)
    assert "_CLIENT_SIGNED_AT_SQL" not in source
    assert "signer_role = 'client'" not in source and "signed_by_client = 1" not in source
    assert gate._proof_client_signed_at is proof.client_signed_at
    assert "p.render_hash = cd.checksum_sha256" in gate._STRATEGY_BINDING_FILTER
