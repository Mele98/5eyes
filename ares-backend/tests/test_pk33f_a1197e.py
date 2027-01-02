"""PK-33f (A1197e, H-400): Nachbesserung PK-33e.

* P2-1: Ueberschriften ueber EINEN Helfer (``header.guard_headings``,
  ``HeadingBreak`` = CondPageBreak vor der Ueberschrift) statt keepWithNext auf
  den ganzen Folgeblock -- Tabellen fliessen, keine fast leere Seite.
* P2-2: jeder Klauselkopf ist eine Ueberschrift (Stil); der Waechter erkennt
  Ueberschriften strukturell (Absatzstil des zuletzt gesetzten Flowables je
  Seite), nie am Text.
* P2-3: Kenntniszeile nach der Hausregel (Dezimalpunkt, Half-up, grosster Rest
  ueber die ganze Strategie) -- dieselbe Zahl wie der Beratungsbericht.
* P2-4: kasusneutrale Kenntniszeile mit Kundenbezeichnung, nie ein Rohschluessel.
* P2-5: Zielkonflikte im Protokoll aus ``body_client`` («Titel. Text.»).
* P3: «nicht ausweisbar» einmal je Zeile, ein Text fuer die Transaktionskosten,
  Vertragstitel ohne Ueberlappung, ein Datumsformat im Fuss.

Reine Renderer-Tests (keine DB); Stichtag fest 02.01.2027.
"""
from __future__ import annotations

import io
import re
from contextlib import contextmanager
from datetime import date
from fractions import Fraction

import pytest

import core.customer_terms as ct

REPORT_DATE = date(2027, 1, 2)
LONG = " ".join(["Der Kunde wünscht eine breit diversifizierte Anlage mit Fokus auf Kapitalerhalt "
                 "und moderatem Wachstum."] * 9)


# --- Layout-Protokoll: je Dokument (Seite, Flowable, Fuellstand nach dem Flowable) ---------------


@contextmanager
def layout_trace():
    """Zeichnet je gebautem Dokument jedes gesetzte Flowable mit Seite und
    Fuellstand des Rahmens auf (ReportLab ``afterFlowable``)."""
    from reportlab.platypus.doctemplate import BaseDocTemplate

    docs: dict[int, list] = {}
    original = BaseDocTemplate.afterFlowable

    def after(self, flowable):
        frame = getattr(self, "frame", None)
        fill = (frame._y2 - frame._y) / (frame._y2 - frame._y1) if frame is not None else 0.0
        docs.setdefault(id(self), []).append((self.page, flowable, fill))
        return original(self, flowable)

    BaseDocTemplate.afterFlowable = after
    try:
        yield docs
    finally:
        BaseDocTemplate.afterFlowable = original


def pages_of(records) -> dict[int, list]:
    """Seite -> gesetzte Inhalte (ohne Abstaende und Steuerelemente)."""
    from reportlab.platypus import Spacer
    from reportlab.platypus.doctemplate import ActionFlowable
    pages: dict[int, list] = {}
    for page, flowable, fill in records:
        items = pages.setdefault(page, [])
        if not isinstance(flowable, (Spacer, ActionFlowable)):
            items.append((flowable, fill))
    return pages


def orphan_headings(docs) -> list:
    """(Seite, Text): Seiten, deren zuletzt gesetzter Inhalt eine Ueberschrift ist."""
    from services.pdf.components.header import is_heading
    out = []
    for records in docs.values():
        for page, items in pages_of(records).items():
            if not items:
                continue
            last = items[-1][0]
            if is_heading(last):
                out.append((page, last.getPlainText() if hasattr(last, "getPlainText") else repr(last)))
    return out


def fills(records) -> list[float]:
    """Fuellstand je Seite (hoechster Stand nach einem gesetzten Element)."""
    out: dict[int, float] = {}
    for page, _flowable, fill in records:
        out[page] = max(out.get(page, 0.0), fill)
    return [out[p] for p in sorted(out)]


def _ctx():
    from services.pdf.base import PDFContext
    return PDFContext(mandate_name="Probe", advisor_name="A", report_date=REPORT_DATE, audit_hash=None)


def _protokoll(n_entries: int, **extra) -> bytes:
    from services.pdf.base import ProtokollData
    from services.pdf.reportlab_renderer import ReportLabRenderer
    entries = [{"entry_date": "2026-12-%02d" % (1 + i % 28), "entry_type": "Beratung", "title": f"Entscheid {i + 1}",
                "description": "Besprechung der Strategie, der Kosten und der Risiken. " * 2,
                "decision": "Angenommen", "status": "Dokumentiert"} for i in range(n_entries)]
    data = ProtokollData(mandate_number="M-1", entries=entries, advice_sections_required=True,
                         client_needs=LONG, recommendation_reasons=LONG,
                         warnings_given=("Risikohinweis Aktien",), information_given=("Risikobroschüre abgegeben",),
                         **extra)
    return ReportLabRenderer().render_protokoll(_ctx(), data)


# --- P2-1 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("n", [1, 8, 14, 40])
def test_p2_1_protocol_table_flows_without_near_empty_page_or_orphan(n):
    with layout_trace() as docs:
        pdf = _protokoll(n)
    (records,) = docs.values()
    page_fills = fills(records)
    assert not orphan_headings(docs), orphan_headings(docs)
    # keine Seite vor der letzten unter 60 % (keepWithNext liess 6 % zurueck)
    assert all(f >= 0.6 for f in page_fills[:-1]), page_fills
    import pypdf
    pages = len(pypdf.PdfReader(io.BytesIO(pdf)).pages)
    assert pages == len(page_fills)
    if n == 8:
        assert pages == 3, page_fills  # Probe A1197e: 3 Seiten (mit keepWithNext 4)


def _retro_doc(n_products: int, offset_mm: float):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.components.kostenausweis import build_retrocession_flowables
    from services.pdf.fonts import make_doc_template
    data = {"currency": "CHF", "product_retrocessions": {"lines": [
        {"status": "unknown", "product_name": f"Globaler Aktienfonds mit langem Namen Nr. {i + 1}",
         "isin": f"CH00000000{i:02d}", "treatment_label": "nicht als retrozessionsfrei behandelt"}
        for i in range(n_products)]}}
    buf = io.BytesIO()
    doc = make_doc_template(buf)
    doc.build([Spacer(1, offset_mm * mm), *build_retrocession_flowables(data, make_advisory_styles())])
    return buf.getvalue()


@pytest.mark.parametrize("n", [1, 40])
def test_p2_1_retro_table_title_never_alone_and_table_starts_on_the_page(n):
    """Titel der Retro-Tabelle an jeder Position der Seite: nie allein am
    Seitenende, und die Tabelle beginnt auf der laufenden Seite, sobald Titel,
    Kopf und erste Zeile Platz haben (keine fast leere Seite)."""
    for offset in range(10, 240, 4):
        with layout_trace() as docs:
            _retro_doc(n, offset)
        (records,) = docs.values()
        assert not orphan_headings(docs), (n, offset, orphan_headings(docs))
        page_fills = fills(records)
        assert all(f >= 0.6 for f in page_fills[:-1]), (n, offset, page_fills)


# --- P2-2 --------------------------------------------------------------------------------------


def _vertrag(praeambel_words: int, clauses) -> None:
    from services.pdf.base import VertragData
    from services.pdf.reportlab_renderer import ReportLabRenderer
    data = VertragData(document_title="Beratungsvertrag", document_type="Beratungsvertrag",
                       praeambel=" ".join(["Wort"] * praeambel_words), haftungsklausel=LONG,
                       ort_unterzeichnung="Zürich", vereinbarungs_datum="2027-01-02",
                       mandate_number="M-1", contract_clauses=tuple(clauses))
    return ReportLabRenderer().render_vertrag(_ctx(), data)


CLAUSES = [(f"Klausel {i + 1} mit Kopf", "Die Parteien vereinbaren Folgendes zu diesem Punkt. " * 4)
           for i in range(12)]


def test_p2_2_no_clause_heading_ends_a_vertrag_page_at_any_position():
    """Jede Verschiebung der Klauseln (Praeambel 0..600 Woerter): kein Klauselkopf
    und keine Abschnittsueberschrift als letzte Zeile einer Seite."""
    found = []
    for words in range(0, 601, 15):
        with layout_trace() as docs:
            _vertrag(words, CLAUSES)
        found += [(words, *o) for o in orphan_headings(docs)]
    assert not found, found[:10]


def test_p2_2_clause_heads_are_headings_by_style_not_by_text():
    from services.pdf.components.header import HEADING_STYLE_NAMES, is_heading
    from services.pdf.documents.vertrag import build_vertrag_flowables
    from services.pdf.base import VertragData
    flowables = build_vertrag_flowables(_ctx(), VertragData(contract_clauses=(("Beendigung", "Text."),
                                                                             ("Gerichtsstand", "Text."))))
    heads = [f for f in flowables if is_heading(f)]
    texts = [f.getPlainText() for f in heads]
    assert "Beendigung" in texts and "Gerichtsstand" in texts, texts  # gemischte Schreibung erkannt
    assert {f.style.name for f in heads} <= HEADING_STYLE_NAMES


def test_p2_2_guard_sees_a_mixed_case_orphan():
    """Positivkontrolle des Waechters: ein fetter Klauselkopf in gemischter
    Schreibung am Seitenende wird erkannt (ohne HeadingBreak)."""
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, Spacer
    from services.pdf.documents.vertrag import _clause_heading_style
    from services.pdf.fonts import make_doc_template
    doc = make_doc_template(io.BytesIO())
    with layout_trace() as docs:
        doc.build([Spacer(1, 236 * mm), Paragraph("Beendigung", _clause_heading_style()), Paragraph(LONG)])
    assert orphan_headings(docs) == [(1, "Beendigung")]


# --- P2-3 --------------------------------------------------------------------------------------

# s3-Strategie (Stiftung, G5 A1197e): CHF-Betraege je Anlageklasse
S3_CHF = {"Aktien": 1_511_475, "Immobilien": 218_715, "Obligationen": 209_670,
          "Alternative": 61_668, "Liquidität": 54_062}
S3_SLEEVES = [
    {"asset_class": "Aktien", "sub_asset_class": "Aktien Schweiz", "target_weight_bps": 3676},
    {"asset_class": "Aktien", "sub_asset_class": "Aktien Welt", "target_weight_bps": 3677},
    {"asset_class": "Immobilien", "sub_asset_class": "Immobilien Schweiz", "target_weight_bps": 1064},
    {"asset_class": "Obligationen", "sub_asset_class": "Obligationen CHF", "target_weight_bps": 1020},
    {"asset_class": "Alternative", "sub_asset_class": "Gold / Rohstoffe", "target_weight_bps": 300},
    {"asset_class": "Liquidität", "sub_asset_class": "Geldmarktfonds", "target_weight_bps": 263},
]


def _oracle_tenths(amounts: dict) -> dict:
    """Unabhaengig: Anteile als Fraction, grosster Rest auf Zehntelprozent."""
    total = sum(amounts.values())
    exact = {k: Fraction(v * 1000, total) for k, v in amounts.items()}
    floors = {k: int(v) for k, v in exact.items()}
    missing = 1000 - sum(floors.values())
    for k in sorted(exact, key=lambda k: -(exact[k] - floors[k]))[:missing]:
        floors[k] += 1
    return floors


def test_p2_3_knowledge_line_uses_the_house_rule_and_sums_to_100():
    import services.knowledge_asset_class_gap as kg
    oracle = _oracle_tenths(S3_CHF)
    assert oracle["Immobilien"] == 107 and sum(oracle.values()) == 1000  # Handrechnung: 10.640 -> 10.7
    # die bps der Strategie tragen dieselben Anteile (Stichprobe der Orakelwerte)
    assert {k: round(Fraction(v * 10000, sum(S3_CHF.values()))) for k, v in S3_CHF.items()} == {
        "Aktien": 7353, "Immobilien": 1064, "Obligationen": 1020, "Alternative": 300, "Liquidität": 263}
    result = kg.evaluate_knowledge_gaps(S3_SLEEVES, None)
    shown = {f["asset_class"]: f["weight_display"] for f in result["findings"]}
    expected = {("Liquiditaet" if k == "Liquidität" else k): f"{v // 10}.{v % 10} %" for k, v in oracle.items()}
    assert shown == expected, shown
    tenths = sum(int(t.replace(" %", "").replace(".", "")) for t in shown.values())
    assert tenths == 1000  # 100.0 %
    lines = [ct.knowledge_gap_customer_line(f["customer_label"], f["weight_display"]) for f in result["findings"]]
    assert any(line.startswith("Anlageklasse Immobilien (10.7 % der Strategie)") for line in lines), lines
    # dieselbe Zahl in App/Reasoning (Beratermeldung) und im Beratungsbericht (Anlageklassen)
    assert all("(10.7 %)" in f["message"] for f in result["findings"] if f["asset_class"] == "Immobilien")
    from core.presentation_rounding import allocation_pct_texts
    report = allocation_pct_texts({"equities": 7353, "bonds": 1020, "real_estate": 1064,
                                   "alternatives": 300, "liquidity": 263})
    assert report["real_estate"] == "10.7 %"
    assert not any(re.search(r"\d,\d", line) for line in lines)


@pytest.mark.parametrize("bps, text", [(1025, "10.3 %"), (1035, "10.4 %"), (7346, "73.5 %")])
def test_p2_3_half_up_exact_not_float(bps, text):
    import services.knowledge_asset_class_gap as kg
    result = kg.evaluate_knowledge_gaps(
        [{"asset_class": "Aktien", "sub_asset_class": None, "target_weight_bps": bps},
         {"asset_class": "Obligationen", "sub_asset_class": None, "target_weight_bps": 10000 - bps}],
        {"Obligationen": {"known": True}})
    (finding,) = result["findings"]
    assert finding["weight_display"] == text


def test_p2_3_no_second_percent_formatter():
    import services.knowledge_asset_class_gap as kg
    assert not hasattr(kg, "_fmt_pct")
    import inspect
    src = inspect.getsource(kg) + inspect.getsource(ct.knowledge_gap_customer_line)
    assert ':.1f' not in src and '.replace(".", ",")' not in src


# --- P2-4 --------------------------------------------------------------------------------------


def _all_label_cases():
    import services.knowledge_asset_class_gap as kg
    cases = [(klass, None) for klass in kg.ASSET_CLASS_TO_ROWS]
    cases += [("Alternative" if sub not in ("Geldmarktfonds", "Festgeld", "Kontoguthaben") else "Liquidität", sub)
              for sub in kg.SUB_CLASS_TO_ROWS]
    cases += [("equities", None), ("equities", "Aktien Schweiz"), ("alternatives", None), ("bonds", None),
              ("real_estate", None), ("liquidity", "Geldmarktfonds"), ("alternatives", "Infrastruktur"),
              ("alternatives", "alternatives"), ("Rohstoffe", None), ("commodities", None)]
    return cases


RAW_KEYS = ("equities", "bonds", "real_estate", "alternatives", "liquidity", "commodities", "Liquiditaet")


@pytest.mark.parametrize("asset_class, sub", _all_label_cases())
def test_p2_4_knowledge_line_is_case_neutral_and_never_a_raw_key(asset_class, sub):
    import services.knowledge_asset_class_gap as kg
    result = kg.evaluate_knowledge_gaps(
        [{"asset_class": asset_class, "sub_asset_class": sub, "target_weight_bps": 10000}], None)
    for finding in result["findings"]:
        line = ct.knowledge_gap_customer_line(finding["customer_label"], finding["weight_display"])
        label = line.split("Anlageklasse ", 1)[1].split(" (", 1)[0]
        assert line.startswith("Anlageklasse ") and line.endswith(
            "keine Kenntnisse erfasst. Vor einer Anlage ist eine Aufklärung erforderlich."), line
        assert not re.search(r"\b(?:zu|in)\s+" + re.escape(finding["label"]), line), line
        assert not any(re.search(rf"\b{re.escape(k)}\b", line) for k in RAW_KEYS), line
        assert not re.fullmatch(r"[a-z_]+", label) and not re.search(r"(?:^|– )[a-z_]+$", label), line


def test_p2_4_class_label_comes_from_customer_terms():
    assert ct.knowledge_gap_label("alternatives", "Edelmetalle") == \
        f"{ct.STRESS_BUCKET_LABELS['alternatives']} – Edelmetalle"
    assert ct.knowledge_gap_label("liquidity", None) == ct.STRESS_BUCKET_LABELS["liquidity"]
    assert ct.knowledge_gap_label("alternatives", "alternatives") == "Alternative Anlagen"
    assert ct.knowledge_gap_label("commodities", None) == ct.KNOWLEDGE_GAP_OTHER_CLASS_LABEL


# --- P2-5 --------------------------------------------------------------------------------------

ADVISOR_INSTRUCTION = re.compile(
    r"aufkl(?:ä|ae)ren\s*[.!]|einholen\b|erg(?:ä|ae)nzen\s*[.!]|neu\s+erheben|Freigabe\b[^.]*\bblockiert"
    r"|\bbitte\b|neu\s+berechnen|Optionen:", re.IGNORECASE)


def _conflict_messages():
    import services.allocation_messages as am
    values = dict(goal_label="Eigenheim", profile_label="Ausgewogen", prob=41, goal_a="Eigenheim",
                  goal_b="Weltreise", goal_list="Eigenheim, Weltreise", event_label="Pensionierung",
                  reserve="CHF 900'000", wealth="CHF 800'000", bucket_labels="Aktien", score_bucket="5")
    return [m for m in (am.format_message(code, **values) for code in am.MESSAGE_TEMPLATES)
            if m["severity"] == "conflict"]


def _pdf_text(pdf: bytes) -> str:
    import pypdf
    return " ".join(" ".join((p.extract_text() or "").split()) for p in pypdf.PdfReader(io.BytesIO(pdf)).pages)


def test_p2_5_protocol_conflicts_print_the_client_text_never_the_advisor_text():
    messages = _conflict_messages()
    assert len(messages) >= 7
    text = _pdf_text(_protokoll(0, conflict_messages=messages))
    for msg in messages:
        head = " ".join(msg["title"].split()).rstrip(".")
        first_client = " ".join(msg["body_client"].split()).split(". ")[0]
        assert f"{head}. {first_client}" in text, (msg["code"], text[:400])
        for sentence in re.split(r"(?<=[.!?])\s+", " ".join(msg["body_advisor"].split())):
            if len(sentence) > 25:
                assert sentence not in text, (msg["code"], sentence)
    assert not ADVISOR_INSTRUCTION.search(text), ADVISOR_INSTRUCTION.search(text)
    assert not re.search(r"— [A-ZÄÖÜ]", text)


@pytest.mark.parametrize("fact", [
    "Wir werden Sie laufend informieren.",
    "Ihr Berater wird die Angaben prüfen.",
    "Wir sollten gemeinsam die Höhe der Reserve prüfen.",
    "Die vorgesehene Liquiditätsreserve ist höher als das Vermögen, das wir für Sie anlegen.",
    "Information und Dokumentation erfolgen im Beratungsgespräch.",
])
def test_p2_5_filter_keeps_facts(fact):
    assert ct.customer_gate_text(fact) == fact


@pytest.mark.parametrize("instruction", [
    "Kunde über Aktien aufklären.",
    "Aufklärung einholen und Dossier aktualisieren.",
    "Risikoprofil neu erheben.",
    "Unterschrift des Kunden einholen.",
    "Eingaben ergänzen.",
    "Die Begründung ist zu erfassen.",
    "Ohne dokumentierte Begründung ist die Freigabe der Empfehlung blockiert.",
])
def test_p2_5_filter_drops_instructions(instruction):
    assert ct.customer_gate_text(f"Tatsache bleibt. {instruction}") == "Tatsache bleibt."


# --- P3 ----------------------------------------------------------------------------------------


def test_p3_not_disclosable_once_per_row_and_one_text_for_totals_and_tiles():
    from reportlab.platypus import Table
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.components.kostenausweis import _cost_table, _summary_metrics
    from tests.test_h318b_depotcheck import _not_disclosable_payload
    assert not hasattr(ct, "KPI_WITHOUT_TRANSACTION_NOTE")
    payload = _not_disclosable_payload()
    table = _cost_table(payload["cost_items"], payload["totals"], make_advisory_styles(), compact=True,
                        missing=ct.not_disclosable_transaction_row(payload))
    assert isinstance(table, Table)
    rows = [[c.getPlainText() if hasattr(c, "getPlainText") else str(c) for c in row] for row in table._cellvalues]
    (row,) = [r for r in rows if r[0] == ct.TRANSACTION_NOT_DISCLOSABLE_LABEL]
    assert " ".join(row).count(ct.NOT_DISCLOSABLE_TEXT) == 1, row
    assert ("SPAN", rows.index(row)) in {(cmd[0], cmd[1][1]) for cmd in table._spanCmds}
    tile = _summary_metrics(payload, payload.get("totals") or {}, make_advisory_styles(), compact=True)
    texts = [[r[0].getPlainText() for r in t._cellvalues] for t in tile._cellvalues[0]]
    assert {t[0]: t[-1] for t in texts}["EINMALIG"] == ct.TOTAL_WITHOUT_TRANSACTION_TEXT


def test_p3_vertrag_title_does_not_overlap_document_type():
    from services.pdf.documents.vertrag import _title_style
    style = _title_style()
    assert style.leading >= 1.2 * style.fontSize


def test_p3_footer_has_one_date_format():
    text = _pdf_text(_protokoll(1))
    assert re.search(r"Erzeugt: \d{2}\.\d{2}\.\d{4} \d{2}:\d{2}", text), text[-300:]
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", text)
