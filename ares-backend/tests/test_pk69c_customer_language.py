"""pk69c (Koordinator 29.12., PR #1182): Vertragsbindung der Rechtlichen
Hinweise und Kundensprache in allen Kundenkanaelen.

1. «im Rahmen des mit Ihnen vereinbarten …auftrags», «Bestandteil des
   …auftrags», «dem mit Ihnen abgeschlossenen Vertrag» nur, wenn fuer dieses
   Mandat ein Vertragsabschluss belegt ist
   (``recommendation_release_gate.contract_concluded_at``); sonst neutral
   «informiert Sie im Rahmen unserer Beratung» (wie die Protokollbindung
   C-H355-03, fail-closed).
2. Kunden-PDF: «Nachweis der Prüfungen» statt «Compliance-Audit» (die
   Berater-Fassung bleibt).
3. Kundensprache: «Maximaler Verlust», keine «Prüfsumme», Daten TT.MM.JJJJ,
   «Zins- und Aktienrückgang 2022».
"""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from io import BytesIO
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from core import customer_terms as terms
from services.pdf.base import AnlagestrategieData, BacktestData, PDFContext
from services.pdf.components import static_texts as st
from services.pdf.reportlab_renderer import ReportLabRenderer
from tests.customer_pdf_forbidden_patterns import contract_claim_hits, forbidden_hits

MANDATE_TYPES = ("Vermögensverwaltung", "Anlageberatung", "Finanzplanung", "Reporting only", None)
DOCUMENTS = (st.DOCUMENT_STRATEGY, st.DOCUMENT_BACKTEST)


def _flat(paragraphs) -> str:
    return " ".join(" ".join(paragraphs).split())


# ---------------------------------------------------------------------------
# 1. Vertragsbindung
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mandate_type", MANDATE_TYPES)
@pytest.mark.parametrize("document", DOCUMENTS)
@pytest.mark.parametrize("jurisdiction", ("CH", "DE", None))
def test_disclaimer_without_contract_claims_no_agreement(mandate_type, document, jurisdiction):
    text = _flat(st.disclaimer_paragraphs(mandate_type, jurisdiction, document=document))
    assert contract_claim_hits(text) == [], text
    assert "informiert Sie im Rahmen unserer Beratung" in text
    assert "keine Garantie" in text
    # die Haftung bleibt benannt, ohne einen abgeschlossenen Vertrag zu behaupten
    assert "Unsere Haftung richtet sich nach den gesetzlichen Bestimmungen" in text


@pytest.mark.parametrize("document", DOCUMENTS)
def test_default_is_the_neutral_wording(document):
    neutral = st.disclaimer_paragraphs("Anlageberatung", "CH", document=document, contract_concluded=False)
    assert st.disclaimer_paragraphs("Anlageberatung", "CH", document=document) == neutral
    assert st.DISCLAIMER_TEXT == st.disclaimer_paragraphs(None, "CH")
    assert contract_claim_hits(_flat(st.DISCLAIMER_TEXT)) == []


def test_contract_wording_only_with_contract_evidence():
    vv = _flat(st.disclaimer_paragraphs("Vermögensverwaltung", "CH", contract_concluded=True))
    ab = _flat(st.disclaimer_paragraphs("Anlageberatung", "CH", contract_concluded=True))
    fp = _flat(st.disclaimer_paragraphs("Finanzplanung", "CH", contract_concluded=True))
    bt = _flat(st.disclaimer_paragraphs("Anlageberatung", "CH", document=st.DOCUMENT_BACKTEST,
                                        contract_concluded=True))
    # pk69e (A1182b P1-1): Vertrag allein -- die Strategie wird erst mit der Unterschrift
    # unter diese Fassung Teil des Auftrags; mit Fassung «Bestandteil des …auftrags».
    assert "verbindlicher Teil Ihres Vermögensverwaltungsauftrags wird er erst mit Ihrer Unterschrift" in vv
    agreed = _flat(st.disclaimer_paragraphs("Vermögensverwaltung", "CH", contract_concluded=True,
                                            strategy_agreed=True))
    assert "Bestandteil des Vermögensverwaltungsauftrags" in agreed
    assert "im Rahmen des mit Ihnen vereinbarten Anlageberatungsauftrags" in ab
    assert "im Rahmen des mit Ihnen vereinbarten Finanzplanungsauftrags" in fp
    for text in (vv, ab, fp, bt):
        assert "Haftung richtet sich nach dem mit Ihnen abgeschlossenen Vertrag" in text
        assert "sobald er abgeschlossen ist" not in text
    # die Fassungen unterscheiden sich nur im Vertragsbezug
    pre = st.disclaimer_paragraphs("Anlageberatung", "CH")
    post = st.disclaimer_paragraphs("Anlageberatung", "CH", contract_concluded=True)
    assert pre[1:] == post[1:] and pre[0] != post[0]


def test_liability_sentence_is_replaced_not_silently_kept():
    """Die neutrale Haftungsfassung ersetzt den Satz in beiden Sorgfaltstexten;
    aendert sich der Satz, faellt dieser Test (kein stilles Weiterdrucken)."""
    assert st._LIABILITY_CONCLUDED in st._DISCLAIMER_CARE
    assert st._LIABILITY_CONCLUDED in st._DISCLAIMER_CARE_BACKTEST


def test_summary_names_the_mandate_only_with_contract():
    pre = st.zusammenfassung_paragraphs("Vermögensverwaltung")[2]
    post = st.zusammenfassung_paragraphs("Vermögensverwaltung", contract_concluded=True)[2]
    assert "im Rahmen des Vermögensverwaltungsauftrags" in post
    assert contract_claim_hits(pre) == [] and "nach Abschluss des Vermögensverwaltungsauftrags" in pre
    unknown_pre = st.zusammenfassung_paragraphs(None)[2]
    assert contract_claim_hits(unknown_pre) == []
    assert "mit Ihnen abgeschlossenen Vertrag" in st.zusammenfassung_paragraphs(None, contract_concluded=True)[2]
    # Anlageberatung nennt keinen Auftrag -- unabhaengig vom Nachweis
    assert (st.zusammenfassung_paragraphs("Anlageberatung")[2]
            == st.zusammenfassung_paragraphs("Anlageberatung", contract_concluded=True)[2])


@pytest.mark.parametrize("mandate_type", MANDATE_TYPES)
def test_strategy_texts_say_agreed_only_with_contract(mandate_type):
    """pk69d (H-363 W-1, wie C-H355-05): ohne Vertragsnachweis kein «vereinbart»
    in Investitionsansatz, Zusammenfassung und Rechtlichen Hinweisen; mit
    Nachweis bleibt der bisherige Wortlaut."""
    pre = _flat([*st.investitionsansatz_paragraphs("CHF", mandate_type=mandate_type),
                 *st.zusammenfassung_paragraphs(mandate_type)])
    assert contract_claim_hits(pre) == [], contract_claim_hits(pre)
    # pk69e (A1182b P1-1): der Vertrag allein macht die Strategie nicht «vereinbart»;
    # dafuer muss der Kunde genau diese Fassung unterschrieben haben.
    contract_only = _flat([
        *st.investitionsansatz_paragraphs("CHF", mandate_type=mandate_type, contract_concluded=True),
        *st.zusammenfassung_paragraphs(mandate_type, contract_concluded=True)])
    assert "vereinbart" not in contract_only
    post = _flat([*st.investitionsansatz_paragraphs("CHF", mandate_type=mandate_type, contract_concluded=True,
                                                    strategy_agreed=True),
                  *st.zusammenfassung_paragraphs(mandate_type, contract_concluded=True, strategy_agreed=True)])
    if mandate_type in ("Vermögensverwaltung", "Anlageberatung"):
        assert "dieser Strategie" in pre and "Bandbreiten dieser Strategie" in pre
        assert "dieser Strategie" in contract_only and "Bandbreiten dieser Strategie" in contract_only
        assert "der vereinbarten Strategie" in post and "vereinbarten Bandbreiten" in post


def test_agreed_guard_catches_the_claim_and_spares_conditions():
    assert contract_claim_hits("Wir bleiben bei der vereinbarten Strategie.")
    assert contract_claim_hits("innerhalb der vereinbarten Bandbreiten")
    assert contract_claim_hits("den vereinbarten Handlungskorridor")
    assert contract_claim_hits("erbringen wir nur, wenn sie gesondert vereinbart ist.") == []
    assert contract_claim_hits("Noch nicht vereinbart.") == []
    # pk69e (A1182b P2-4): die Ausnahme der Bandbreiten-Abweichung entfaellt -- vor dem
    # Kundennachweis steht der neutrale Wortlaut (customer_terms.band_deviation_texts).
    assert contract_claim_hits("Für folgende Anlageklassen wurde mit Ihnen eine Bandbreite vereinbart")
    assert contract_claim_hits("Vereinbarte Bandbreite")


def _ctx(**overrides) -> PDFContext:
    return replace(PDFContext(
        mandate_name="Hans Muster", advisor_name="Anna Berater", advisor_org="Muster Partner AG",
        report_date=date(2026, 12, 29), audit_hash="abc123def456789012345678", locale="de-CH",
    ), **overrides)


def _pdf_text(pdf_bytes: bytes) -> str:
    return re.sub(r"\s+", " ", "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf_bytes)).pages))


def _strategy_data(**overrides) -> AnlagestrategieData:
    values = dict(
        target_allocation_bps={"equities": 6000, "bonds": 3000, "real_estate": 500,
                               "alternatives": 0, "liquidity": 500},
        cma_expected_return_bps=485, cma_expected_vol_bps=1120, horizon_years=10,
        risk_profile_label="Wachstumsorientiert", risk_score_x10=75,
        mandate_number="M-100001", advisory_wealth_rappen=1_000_000_00,
    )
    values.update(overrides)
    return AnlagestrategieData(**values)


@pytest.mark.parametrize("mandate_type", ("Vermögensverwaltung", "Anlageberatung"))
def test_rendered_strategy_follows_the_contract_flag(mandate_type):
    renderer = ReportLabRenderer()
    pre = _pdf_text(renderer.render_anlagestrategie(_ctx(mandate_type=mandate_type, jurisdiction="CH"),
                                                    _strategy_data()))
    contract_only = _pdf_text(renderer.render_anlagestrategie(
        _ctx(mandate_type=mandate_type, jurisdiction="CH", contract_concluded=True), _strategy_data()))
    post = _pdf_text(renderer.render_anlagestrategie(
        _ctx(mandate_type=mandate_type, jurisdiction="CH", contract_concluded=True, strategy_agreed=True),
        _strategy_data()))
    # pk69e: ein Entwurf ist nie die unterschriebene Fassung (ctx.strategy_wording_agreed).
    draft = _pdf_text(renderer.render_anlagestrategie(
        _ctx(mandate_type=mandate_type, jurisdiction="CH", contract_concluded=True, strategy_agreed=True,
             watermark_mode="vorvertrag"), _strategy_data()))
    assert contract_claim_hits(pre) == [], contract_claim_hits(pre)
    assert "informiert Sie im Rahmen unserer Beratung" in pre
    assert contract_claim_hits(post), "mit Vertragsnachweis fehlt der Vertragswortlaut"
    # pk69d: der Investitionsansatz folgt demselben Nachweis wie die Rechtlichen Hinweise.
    assert "der vereinbarten Strategie" in post and "dieser Strategie" in pre
    for text in (contract_only, draft):
        assert "vereinbarten Strategie" not in text and "vereinbarte Strategie" not in text
        assert "dieser Strategie" in text


def test_rendered_backtest_follows_the_contract_flag():
    data = BacktestData(mandate_number="M-100001", initial_value_rappen=500_000_00)
    renderer = ReportLabRenderer()
    pre = _pdf_text(renderer.render_backtest(_ctx(mandate_type="Anlageberatung", jurisdiction="CH"), data))
    post = _pdf_text(renderer.render_backtest(
        _ctx(mandate_type="Anlageberatung", jurisdiction="CH", contract_concluded=True), data))
    assert contract_claim_hits(pre) == [] and "sobald er abgeschlossen ist" in pre
    assert "mit Ihnen abgeschlossenen Vertrag" in post


# pk69e (A1182b P1-1): der Nachweis wird nicht mehr weggepatcht -- Tests mit
# echten Signaturzeilen in tests/test_pk69e_a1182b.py.


# ---------------------------------------------------------------------------
# 2./3. Kundensprache
# ---------------------------------------------------------------------------

def test_customer_terms_use_customer_language():
    assert terms.MAX_DRAWDOWN_LABEL == "Maximaler Verlust"
    assert terms.COMPLIANCE_PROOF_TITLE == "Nachweis der Prüfungen"
    for text in (terms.DRAWDOWN_LABEL_ANNUAL, terms.DRAWDOWN_LABEL_DAILY,
                 terms.NOTICE_DRAWDOWN_ANNUAL, terms.NOTICE_DRAWDOWN_DAILY):
        assert "Drawdown" not in text and "Maximaler Verlust" in text
    assert terms.drawdown_label("daily") == "Maximaler Verlust (Tageswerte)"
    assert terms.drawdown_label("annual") == "Maximaler Verlust (Jahresendwerte)"


@pytest.mark.parametrize("raw,shown", [
    ("Stand 2026-12-28)", "Stand 28.12.2026)"),
    ("2026-01-01 – 2040-12-31", "01.01.2026 – 31.12.2040"),
    ("gültig ab 2026-12-01; Beleg H-317", "gültig ab 01.12.2026; Beleg H-317"),
    ("Dotcom-Crash 2000-2002", "Dotcom-Crash 2000-2002"),
    ("ID x2026-01-01", "ID x2026-01-01"),
    ("2026-01-011", "2026-01-011"),
    ("", ""),
    (None, ""),
])
def test_iso_dates_become_swiss_dates(raw, shown):
    assert terms.swiss_dates_in_text(raw) == shown


def test_customer_references_drop_hashes_and_the_word_pruefsumme():
    uuid = "3f2b9c1e-1111-2222-3333-444455556666"
    text = terms.customer_reference_text(
        f"Nr. {uuid} · SHA-256 {'ab' * 32} · Nachweis geprüft · signiert 2026-12-01")
    # Zusatz Koordinator: keine Kennung beim Kunden, auch nicht gekuerzt.
    assert text == "Nachweis geprüft · signiert 01.12.2026"
    assert terms.customer_reference_text(f"Entscheid {uuid} (SHA-256 {'cd' * 6})") == "Entscheid"
    assert terms.customer_reference_text(f"Signoff {uuid} · geprüft") == "Signoff · geprüft"
    assert terms.customer_reference_text("Präferenz erfasst") == "Präferenz erfasst"
    assert "Prüfsumme" not in terms.customer_reference_text("SHA-256 abc")


def test_stress_scenario_has_a_customer_name_and_the_catalog_stays_bound():
    from core.stress_catalog import STRESS_CATALOG
    from services import backtest_stress

    bond = next(sc for sc in STRESS_CATALOG if sc["id"] == "bonds_crash_2022")
    # der Katalog (und sein Hash, Golden «backtest_stress.catalog») bleibt
    assert bond["label"] == "Bond-Crash + Equity-Bear 2022"
    assert terms.stress_scenario_name(bond) == "Zins- und Aktienrückgang 2022"
    other = next(sc for sc in STRESS_CATALOG if sc["id"] != "bonds_crash_2022")
    assert terms.stress_scenario_name(other) == other["label"]
    note = terms.stress_source_note(backtest_stress._SCENARIOS, {})
    assert "Bond-Crash" not in note and "Equity-Bear" not in note


def test_stress_payload_and_notes_use_the_customer_name():
    from services import backtest_stress

    class _Fx:  # wie test_h311_wm_honesty: Katalogwerte ohne Umrechnung
        reference_currency = "USD"

        def ratio(self, *_a):
            return 1.0

    bond = next(sc for sc in backtest_stress._SCENARIOS if sc["id"] == "bonds_crash_2022")
    out = backtest_stress._compute_scenario_path(bond, {"equities": 6000, "bonds": 4000}, _Fx())
    assert out["label"] == "Zins- und Aktienrückgang 2022"
    assert out["recovery_reference"]["event"] == "Zins- und Aktienrückgang 2022"


def _story_text(story) -> str:
    from reportlab.platypus import Paragraph

    out: list[str] = []

    def walk(obj):
        if isinstance(obj, Paragraph):
            out.append(obj.getPlainText())
        for attr in ("_cellvalues", "_content"):
            for item in getattr(obj, attr, None) or []:
                for sub in (item if isinstance(item, (list, tuple)) else [item]):
                    walk(sub)
        if isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)

    walk(story)
    return "\n".join(out)


def test_customer_pdf_titles_the_checks_advisor_annex_keeps_compliance_audit():
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.components.compliance_audit import render_compliance_audit_section
    from tests.test_advisory_report_pdf import _make_minimal_payload

    payload = _make_minimal_payload()
    customer: list = []
    advisor: list = []
    render_compliance_audit_section(payload, customer, make_advisory_styles())
    render_compliance_audit_section(payload, advisor, make_advisory_styles(), advisor_annex=True)
    assert "Nachweis der Prüfungen" in _story_text(customer)
    assert "Compliance-Audit" not in _story_text(customer)
    assert "Compliance-Audit" in _story_text(advisor)


def test_advisory_report_pdf_toc_and_section_use_the_customer_title():
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload
    from tests.test_advisory_report_pdf import _make_minimal_payload

    text = _pdf_text(render_advisory_report_pdf_from_payload(_make_minimal_payload()))
    assert text.count("Nachweis der Prüfungen") >= 2  # Inhaltsverzeichnis und Abschnitt
    assert "Compliance-Audit" not in text


def test_depot_check_data_line_has_dates_but_no_checksum():
    from services.pdf.documents.depotcheck import _snapshot_identity_line

    data = SimpleNamespace(snapshot_hash="abcdef0123456789", as_of="2026-12-29", holdings_as_of="2026-12-20")
    line = _snapshot_identity_line(data)
    assert line == "Datenstand: Bewertungsstichtag 29.12.2026, Bestandsstichtag 20.12.2026."
    no_holdings = _snapshot_identity_line(SimpleNamespace(snapshot_hash="ab", as_of="2026-12-29", holdings_as_of=None))
    assert no_holdings == "Datenstand: Bewertungsstichtag 29.12.2026."


def test_protocol_pdf_drops_the_hash_line():
    from services.pdf.documents.protokoll import _customer_sustainability_line

    assert _customer_sustainability_line(("Nachweis", "Definition abcdef0123 · Erfassung 0123abcdef")) is None
    assert _customer_sustainability_line(("Stand", "bestätigt")) == ("Stand", "bestätigt")


def test_footer_prints_the_creation_time_in_swiss_format():
    from reportlab.pdfgen.canvas import Canvas

    from services.pdf.components.footer import make_footer_callback

    buf = BytesIO()
    canvas = Canvas(buf)
    make_footer_callback(_ctx(mandate_type="Anlageberatung", jurisdiction="CH"))(canvas, None)
    canvas.showPage()
    canvas.save()
    text = _pdf_text(buf.getvalue())
    assert re.search(r"Erzeugt: \d{2}\.\d{2}\.\d{4} \d{2}:\d{2}", text), text
    assert not re.search(r"\d{4}-\d{2}-\d{2}", text), text


def test_guard_catches_the_pk69c_terms():
    for sample, name in (
        ("Max. Drawdown -12 %", "drawdown"),
        ("Prüfsumme 08f028a9", "checksum"),
        ("Sektion 19 Compliance-Audit", "compliance-audit"),
        ("Bond-Crash + Equity-Bear 2022", "scenario-english"),
        ("Stand 2026-12-29", "iso-date"),
    ):
        assert any(hit.startswith(name + ":") for hit in forbidden_hits(sample)), (sample, name)
    assert forbidden_hits("Dotcom-Crash 2000-2002, Stand 29.12.2026, Maximaler Verlust") == []
    for sample in ("im Rahmen des mit Ihnen vereinbarten Anlageberatungsauftrags",
                   "er ist Bestandteil des Vermögensverwaltungsauftrags",
                   "nach dem mit Ihnen abgeschlossenen Vertrag"):
        assert contract_claim_hits(sample), sample


# --- Zusatz Koordinator (Bildpruefung S. 4): keine internen Hashes beim Kunden ---

@pytest.mark.parametrize("sample", [
    "Bewertungsstand 2026-12-29 · FX-Basis ba88f4dedcd5",   # Befund S. 4 (alter Stand)
    "Bewertungsstand 29.12.2026 · Kursbasis Prüfnummer ba88f4dedcd5",
    "Prüfnummer der Eingangsdaten: ab12ab34",
    "Vertragsvorlage v1 · Prüfwert 0a1b2c3d4e5f",
    "Rechtliche Angaben Revision 1 · Prüfnummer a74d0a373eba",
    "Snapshot 0f3e2d1c-4b5a-4968-8776-655443322110",
])
def test_guard_catches_internal_hashes(sample):
    assert any(hit.startswith(("hex-hash:", "fx-basis-hash:", "iso-date:")) for hit in forbidden_hits(sample)), sample


@pytest.mark.parametrize("sample", [
    "Seite 3 Dokument-Nr. 806f34c82be3 Erzeugt: 29.12.2026 23:38",
    "Beratungsentscheid: 3f1c2b9a0d4e · Fassung 1",
    "CHF 1'227'410, M-2026-0001, ISIN CH0012345678, 12345678, 2000-2002, Effekte, deadbeef",
])
def test_guard_allows_the_document_number_and_plain_numbers(sample):
    assert not [h for h in forbidden_hits(sample) if h.startswith("hex-hash:")], sample


def test_valuation_as_of_shows_only_the_swiss_date():
    from core.customer_terms import valuation_as_of_text

    assert valuation_as_of_text("2026-12-29") == "29.12.2026"
    assert valuation_as_of_text("2026-12-29T08:00:00Z") == "29.12.2026"


def test_backtest_pdf_has_no_input_fingerprint():
    data = BacktestData(mandate_number="M-100001", initial_value_rappen=500_000_00,
                        input_evidence_hash="ab" * 32)
    text = _pdf_text(ReportLabRenderer().render_backtest(_ctx(mandate_type="Anlageberatung",
                                                              jurisdiction="CH"), data))
    assert "Prüfnummer" not in text and "abababab" not in text.replace(" ", "")


def test_contract_signoff_consultation_dates_are_swiss():
    from services.pdf.documents.contract_signoff import _consultation_table

    table = _consultation_table([{"entry_date": "2026-12-30", "title": "Jahresgespräch"},
                                 {"status": "offen", "title": "Folgetermin"}])
    cells = [row[0] for row in table._cellvalues[1:]]
    assert cells == ["30.12.2026", "offen"]


def test_hex_allowlist_is_exactly_the_two_justified_references():
    """pk69d: die Hash-Sperre kennt genau zwei begruendete Ausnahmen; eine neue
    Ausnahme braucht eine Begruendung (und faellt hier auf)."""
    from tests.customer_pdf_forbidden_patterns import CUSTOMER_PDF_FORBIDDEN_PATTERNS, HEX_REFERENCE_ALLOWLIST

    assert [prefix for prefix, _why in HEX_REFERENCE_ALLOWLIST] == ["Dokument-Nr. ", "Beratungsentscheid: "]
    assert all(len(why) > 20 for _prefix, why in HEX_REFERENCE_ALLOWLIST)
    assert "hex-hash" in dict((name, pattern) for name, pattern, _ in CUSTOMER_PDF_FORBIDDEN_PATTERNS)
    # pk69e (A1182b P2-1): die Ausnahme gilt nur an fester Stelle und Laenge.
    assert not forbidden_hits("Beratungsentscheid: 3f9a1c2b7d4e · Fassung 2")
    assert forbidden_hits("Entscheid 3f9a1c2b7d4e")
