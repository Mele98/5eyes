"""PK-06/PK-09 (H-339): Kunden-PDFs ohne interne Angaben, ohne Fuellseiten.

Rendert je Fixture (Grundfall mit Depot, gemischter Fall, Depot-Check ohne
Bestand) alle Kundendokumente ueber die Router (Temp-DB) und prueft am
extrahierten Text und an den Seiten:

* Text-Guard: keine Muster aus ``customer_pdf_forbidden_patterns`` (auch im
  Backtest ohne Jahresrenditen; gesperrt entsteht gar kein Dokument);
* Fuellgrad: ausser Deckblatt und letzter Seite ist jede Seite zu mindestens
  25 % belegt (Text und Grafik zwischen Kopf und Fuss);
* Beratungsbericht: Abschnittsnummern laufen ohne Luecke und stimmen mit dem
  Inhaltsverzeichnis; jede Seitenzahl im Inhaltsverzeichnis ist die Seite,
  auf der der Abschnitt tatsaechlich beginnt; ausgelassene Abschnitte stehen
  mit Grund im Anhang und haben keine eigene Seite;
* Depot-Check: jede Seite traegt einen Seitenkopf;
* keine doppelte Erklaerung des Fehlbetrags in der Anlagestrategie.
"""
from __future__ import annotations

import re
from io import BytesIO

import pytest

from tests.customer_pdf_forbidden_patterns import forbidden_hits
from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _request, _seed, _snapshot_and_analysis, session_factory  # noqa: F401
from tests.test_h318b_depotcheck import _mixed_case

pytestmark = pytest.mark.timeout(900)

CASES = ("foundation", "mixed", "no_holdings")
_CACHE: dict[str, dict[str, bytes]] = {}
MIN_FILL = 0.25


def _legal(s, mandate):
    from services.recommendation_release_gate import mandate_tenant_id
    from tests.client_onboarding_fixture import ensure_test_legal_profile, satisfy_contract_layer

    ensure_test_legal_profile(s, mandate_tenant_id(s, mandate))
    satisfy_contract_layer(s, mandate)
    s.commit()


def _render(session_factory, case: str, monkeypatch) -> dict[str, bytes]:  # noqa: F811
    if case in _CACHE:
        return _CACHE[case]
    import config
    from routers.pdf_reports import (
        get_advisory_report_pdf, get_anlagestrategie_pdf, get_backtest_pdf, get_cost_disclosure_pdf,
        get_depotcheck_pdf,
    )

    docs: dict[str, bytes] = {}
    with session_factory() as s:
        if case == "foundation":
            m, adv = _seed(s, HOLD_A, EXT_A[:3])
        elif case == "mixed":
            m, adv = _mixed_case(s)
        else:
            m, adv = _seed(s, {}, [])  # ohne Bestand: reine SOLL-Analyse
        if case == "no_holdings":
            docs["depotcheck"] = get_depotcheck_pdf(
                m.id, _request(), analysis_snapshot_id=None, db=s, current_user=adv).body
        else:
            _snap, ana = _snapshot_and_analysis(s, m, adv)
            docs["depotcheck"] = get_depotcheck_pdf(
                m.id, _request(), analysis_snapshot_id=ana["analysis_snapshot_id"], db=s, current_user=adv).body
            _legal(s, m)
            docs["advisory"] = get_advisory_report_pdf(m.id, request=_request(), db=s, current_user=adv).body
            docs["anlagestrategie"] = get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=adv).body
            docs["kosten"] = get_cost_disclosure_pdf(m.id, _request(), db=s, current_user=adv).body
            # Gesperrt (H-294): kein Kundendokument -- also auch kein «Startkapital CHF 0».
            from core.reason_codes import DomainError

            monkeypatch.setattr(config.settings, "backtest_customer_release", False)
            with pytest.raises(DomainError):
                get_backtest_pdf(m.id, request=_request(), db=s, current_user=adv)
            # Freigegeben, aber ohne vollstaendige Jahresrenditen (leerer Backtest).
            monkeypatch.setattr(config.settings, "backtest_customer_release", True)
            docs["backtest"] = get_backtest_pdf(m.id, request=_request(), db=s, current_user=adv).body
    _CACHE[case] = docs
    return docs


def _pages(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    return [page.extract_text() for page in PdfReader(BytesIO(pdf)).pages]


# Geometrie ohne zusaetzliche Abhaengigkeit: pypdf-Inhaltsstrom (Textmatrix,
# Pfade, XObjects) in Seitenkoordinaten von oben.


def _mul(a, b):
    return [a[0]*b[0]+a[1]*b[2], a[0]*b[1]+a[1]*b[3], a[2]*b[0]+a[3]*b[2], a[2]*b[1]+a[3]*b[3],
            a[4]*b[0]+a[5]*b[2]+b[4], a[4]*b[1]+a[5]*b[3]+b[5]]


def _pt(m, x, y):
    return m[0]*x+m[2]*y+m[4], m[1]*x+m[3]*y+m[5]


def _boxes(page):
    height = float(page.mediabox.height)
    boxes = []

    def text_visitor(text, cm, tm, font_dict, font_size):
        if not text.strip() or text.strip() == "ENTWURF":
            return
        m = _mul(tm, cm)
        x, y = m[4], m[5]
        size = float(font_size or 0) * (abs(m[3]) or 1.0)
        boxes.append(("t", height - y - size, height - y + size * 0.25, 10.0))

    page.extract_text(visitor_text=text_visitor)
    resources = page.get("/Resources") or {}
    _walk(page.get_contents(), page.pdf, resources, [1, 0, 0, 1, 0, 0], height, boxes)
    return boxes, float(page.mediabox.width), height


def _walk(contents, pdf, resources, ctm, height, boxes, depth=0):
    from pypdf.generic import ContentStream

    if contents is None or depth > 4:
        return
    stream = ContentStream(contents, pdf)
    stack, path = [], []
    xobjects = (resources.get("/XObject") or {}) if resources else {}
    for operands, op in stream.operations:
        if op == b"q":
            stack.append(list(ctm))
        elif op == b"Q":
            ctm = stack.pop() if stack else ctm
        elif op == b"cm":
            ctm = _mul([float(v) for v in operands], ctm)
        elif op in (b"m", b"l"):
            path.append(_pt(ctm, float(operands[0]), float(operands[1])))
        elif op == b"c":
            path.append(_pt(ctm, float(operands[4]), float(operands[5])))
        elif op in (b"v", b"y"):
            path.append(_pt(ctm, float(operands[2]), float(operands[3])))
        elif op == b"re":
            x, y, w, h = (float(v) for v in operands)
            path += [_pt(ctm, x, y), _pt(ctm, x + w, y + h)]
        elif op in (b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"):
            if path:
                xs = [p[0] for p in path]
                ys = [p[1] for p in path]
                boxes.append(("d", height - max(ys), height - min(ys), max(xs) - min(xs)))
            path = []
        elif op == b"n":
            path = []
        elif op == b"Do":
            xo = xobjects.get(operands[0])
            if xo is None:
                continue
            xo = xo.get_object()
            if xo.get("/Subtype") == "/Form":
                matrix = [float(v) for v in xo.get("/Matrix", [1, 0, 0, 1, 0, 0])]
                _walk(xo, pdf, xo.get("/Resources") or resources, _mul(matrix, ctm), height, boxes, depth + 1)
            else:
                pts = [_pt(ctm, 0, 0), _pt(ctm, 1, 1)]
                ys = [p[1] for p in pts]
                xs = [p[0] for p in pts]
                boxes.append(("d", height - max(ys), height - min(ys), max(xs) - min(xs)))


def _fill(page) -> float:
    """Belegter Anteil der Hoehe zwischen Kopf (10 %) und Fuss (92 %):
    Vereinigung der Textzeilen und Zeichnungen (pypdf-Inhaltsstrom), ohne
    Wasserzeichen und seitenbreite Trennlinien."""
    boxes, width, height = _boxes(page)
    top, bottom = height * 0.10, height * 0.92
    spans = []
    for kind, y0, y1, w in boxes:
        if y1 < top or y0 > bottom:
            continue
        if kind == "d" and ((y1 - y0 < 1 and w > width * 0.8) or w < 2):
            continue
        spans.append((max(y0, top), min(y1, bottom)))
    spans.sort()
    total, current = 0.0, None
    for a, b in spans:
        if current and a <= current[1]:
            current[1] = max(current[1], b)
        else:
            if current:
                total += current[1] - current[0]
            current = [a, b]
    if current:
        total += current[1] - current[0]
    return total / (bottom - top)


@pytest.mark.parametrize("case", CASES)
def test_customer_pdfs_have_no_internal_texts(session_factory, case, monkeypatch):  # noqa: F811
    docs = _render(session_factory, case, monkeypatch)
    if case != "no_holdings":
        assert "Startkapital: nicht gerechnet" in " ".join("\n".join(_pages(docs["backtest"])).split())
    hits = [
        f"{name} S.{index}: {hit}"
        for name, pdf in docs.items()
        for index, text in enumerate(_pages(pdf), start=1)
        for hit in forbidden_hits(text)
    ]
    assert not hits, "\n".join(hits)


@pytest.mark.parametrize("case", CASES)
def test_no_filler_pages(session_factory, case, monkeypatch):  # noqa: F811
    from pypdf import PdfReader

    docs = _render(session_factory, case, monkeypatch)
    low = []
    for name, pdf in docs.items():
        pages = PdfReader(BytesIO(pdf)).pages
        for index in range(1, len(pages) - 1):  # Deckblatt und letzte Seite ausgenommen
            fill = _fill(pages[index])
            if fill < MIN_FILL:
                low.append(f"{name} S.{index + 1}: {fill:.0%}")
    assert not low, low


def _flat(text: str) -> str:
    """Leerraum vereinheitlicht: Zeilenumbrueche der Textextraktion sind
    plattformabhaengig (Linux-CI vs. Windows), die Wortfolge nicht."""
    return " ".join(text.split())


def _toc_entries(pages: list[str]) -> list[tuple[int, str, int]]:
    toc_page = next((_flat(text) for text in pages if re.search(r"Inhaltsverzeichnis\s*01", text)), None)
    assert toc_page is not None, [_flat(text)[:400] for text in pages[:4]]
    segment = toc_page[re.search(r"Inhaltsverzeichnis\s*(?=01)", toc_page).end():]
    found = re.findall(r"(\d{2})\s*(\S.*?)\s*\.{3,}\s*(\d+)", segment)
    assert found, segment[:600]
    return [(int(nr), title.strip(), int(page)) for nr, title, page in found]


#: Abschnitte ohne «Sektion n»-Titelzeile: Erkennungstext auf der Seite.
_START_MARKERS = {"Unterschrift": ("Nicht zur Unterzeichnung", "Unterschrift")}


def test_advisory_toc_and_section_numbers_match_pages(session_factory, monkeypatch):  # noqa: F811
    pages = _pages(_render(session_factory, "foundation", monkeypatch)["advisory"])
    entries = _toc_entries(pages)
    assert [nr for nr, _t, _p in entries] == list(range(1, len(entries) + 1))
    kickers = [int(n) for text in pages for n in re.findall(r"(?<![\w-])Sektion\s*(\d+)", _flat(text))]
    assert kickers == sorted(set(kickers)), kickers  # jede Nummer einmal, aufsteigend
    assert set(kickers) <= {nr for nr, _t, _p in entries}
    toc_numbers = {nr for nr, _t, _p in entries}
    assert max(kickers) >= len(toc_numbers) - 1  # hoechstens der Unterschriftsblock ohne Titelzeile
    for nr, title, page in entries:
        text = _flat(pages[page - 1])
        markers = _START_MARKERS.get(title)
        if markers:
            assert any(m in text for m in markers), (nr, title, page)
            continue
        assert re.search(rf"Sektion\s*{nr}(?!\d)(?:\s*·[^·]*?)?\s*{re.escape(title)}", text), (nr, title, page, text[:300])


def test_advisory_omitted_sections_listed_with_reason_and_no_own_page(session_factory, monkeypatch):  # noqa: F811
    from core.customer_terms import OMITTED_SECTIONS_TITLE, OMITTED_SECTION_REASONS

    pages = _pages(_render(session_factory, "foundation", monkeypatch)["advisory"])
    whole = "\n".join(pages)
    flat = " ".join(whole.split())
    assert OMITTED_SECTIONS_TITLE in whole
    for title, reason_key in (("Weiteres Vorgehen", "weiteres_vorgehen"),
                              ("Beratungsprotokoll", "beratungsprotokoll")):
        assert f"{title}: {OMITTED_SECTION_REASONS[reason_key]}" in flat
        assert not re.search(rf"Sektion \d+ {re.escape(title)}(?!:)", flat), title
    assert "zu ergänzen" not in whole and "Eintrag anlegen" not in whole


def test_final_report_keeps_mandatory_sections_even_without_content():
    from types import SimpleNamespace

    from services.pdf.documents.advisory_report import MANDATORY_IN_FINAL, advisory_section_plan

    payload = {"weiteres_vorgehen": {}, "beratungsprotokoll": {}, "cost_disclosure": {"data_pending": True}}
    draft = advisory_section_plan(payload, SimpleNamespace(watermark_mode="draft"))
    final = advisory_section_plan(payload, SimpleNamespace(watermark_mode="none"))
    draft_ids = {sid for sid, _t in draft.sections}
    final_ids = {sid for sid, _t in final.sections}
    assert MANDATORY_IN_FINAL <= final_ids
    assert "beratungsprotokoll" not in draft_ids
    assert {sid for sid, _t, _r in draft.omitted} >= {"beratungsprotokoll", "weiteres_vorgehen"}
    assert not ({sid for sid, _t, _r in final.omitted} & MANDATORY_IN_FINAL)


@pytest.mark.parametrize("case", ("foundation", "mixed", "no_holdings"))
def test_depotcheck_every_page_has_a_header(session_factory, case, monkeypatch):  # noqa: F811
    pages = _pages(_render(session_factory, case, monkeypatch)["depotcheck"])
    for index, text in enumerate(pages[1:], start=2):  # Deckblatt ohne Banner
        assert "KUNDENDOSSIER" in text, f"S.{index} ohne Seitenkopf"


def test_shortfall_definition_once_in_anlagestrategie(session_factory, monkeypatch):  # noqa: F811
    flat = " ".join("\n".join(_pages(_render(session_factory, "foundation", monkeypatch)["anlagestrategie"])).split())
    definition = "Differenz zwischen dem Zielbetrag und dem Wert, der in 75 %"
    assert flat.count(definition) == 1, flat.count(definition)
    assert "Differenz zwischen Zielbetrag und dem Wert" not in flat
    assert "Ihre persönliche Ausgangslage Ihre persönliche" not in flat


def test_profile_label_never_breaks_mid_word(session_factory, monkeypatch):  # noqa: F811
    docs = _render(session_factory, "foundation", monkeypatch)
    for name in ("advisory", "anlagestrategie"):
        text = "\n".join(_pages(docs[name]))
        label = "Wachstumsorientiert"
        assert label in text, name
        broken = [label[:k] + "\n" + label[k:] for k in range(3, len(label) - 2)]
        assert not [b for b in broken if b in text or b.replace("\n", "-\n") in text], name


def test_fit_word_font_size_shrinks_to_the_widest_word():
    from reportlab.pdfbase.pdfmetrics import stringWidth

    from services.pdf.styles import FONT_BOLD, fit_word_font_size

    label = "Kapitalerhaltungsorientiert"
    size = fit_word_font_size(label, FONT_BOLD, 16, 120)
    assert 9.0 <= size < 16
    assert stringWidth(label, FONT_BOLD, size) <= 120
    assert fit_word_font_size("Ausgewogen", FONT_BOLD, 16, 300) == 16


def test_signature_blocks_stay_inside_the_advisory_frame():
    from types import SimpleNamespace

    from services.pdf.components.unterschrift import make_signature_block

    frame_width = 150.0  # schmaler als PAGE_SIZE - 24 mm (Beratungsbericht hat breitere Raender)
    for mode in ("draft", "none"):
        for flowable in make_signature_block(SimpleNamespace(watermark_mode=mode, view_reason=None)):
            width, _h = flowable.wrap(frame_width, 2000)
            assert width <= frame_width + 0.5, (mode, type(flowable).__name__, width)


def test_currency_text_without_hedge_advice_at_full_chf():
    from services.advisory_report import _default_erklaerung_waehrungen

    text = _default_erklaerung_waehrungen([{"label": "CHF", "ist_bps": 10000}])
    assert "keine Fremdwährungsanteile" in text and "nicht nötig" in text
    assert "Absicherung kann" not in text and "Hedg" not in text
    partial = _default_erklaerung_waehrungen([{"label": "CHF", "ist_bps": 9190}])
    assert "keine Fremdwährungsanteile" not in partial


def test_credit_quality_table_has_no_zero_rows():
    from services.pdf.components.depotcheck_soll import CREDIT_GROUP_ROWS, make_credit_quality_table

    keys = [key for _label, key in CREDIT_GROUP_ROWS]
    ist = {keys[0]: 6000, keys[-1]: 4000}
    soll = {keys[0]: 10000}
    table = make_credit_quality_table({"ist": ist, "soll": soll})
    labels = [row[0] for row in table._cellvalues[1:]]  # noqa: SLF001
    expected = [label for label, key in CREDIT_GROUP_ROWS if key in ist or key in soll]
    assert labels == expected and len(labels) < len(CREDIT_GROUP_ROWS)


def test_currency_rows_without_any_share_are_dropped():
    from services.pdf.documents.advisory_report import _nonzero_row

    assert _nonzero_row({"ist_bps": 0, "soll_bps": 300})
    assert _nonzero_row({"ist_bps": None, "soll_bps": 0})  # unbekannt bleibt sichtbar
    assert not _nonzero_row({"ist_bps": 0, "soll_bps": 0})
