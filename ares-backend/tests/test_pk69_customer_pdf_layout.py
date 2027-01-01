"""PK-06/PK-09 (H-339): Kunden-PDFs ohne interne Angaben, ohne Fuellseiten.

Rendert je Fixture (Grundfall mit Depot, gemischter Fall, Depot-Check ohne
Bestand) alle Kundendokumente ueber die Router (Temp-DB) und prueft am
extrahierten Text und an den Seiten:

* Text-Guard: keine Muster aus ``customer_pdf_forbidden_patterns`` (auch im
  Backtest ohne Jahresrenditen; gesperrt entsteht gar kein Dokument);
* Fuellgrad: ausser Deckblatt und letzter Seite ist jede Seite zu mindestens
  25 % belegt (Text und Grafik zwischen Kopf und Fuss) -- auch im finalen
  Beratungsbericht (mit Protokoll), in der Assetallocation und in der
  Kundeninformation (H-350 A1/A5); eine helle Hintergrundbox zaehlt nicht
  (nur ihre Textzeilen, H-350 P3-3);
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

from tests.advisory_protocol_fixture import add_protocol_entry
from tests.customer_pdf_forbidden_patterns import contract_claim_hits, dual_precision_hits, forbidden_hits
from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _request, _seed, _snapshot_and_analysis, session_factory  # noqa: F401
from tests.test_h318b_depotcheck import _mixed_case

pytestmark = pytest.mark.timeout(900)

CASES = ("foundation", "mixed", "no_holdings")
#: pk69f (A1182c P2-3): Layout-Sonde und Textwaechter zusaetzlich in einem
#: Vertragszustand -- Vertrag ueber den regulaeren Pfad archiviert, vom Kunden
#: unterschrieben, ebenso die Anlagestrategie dieser Fassung (der Vertrags-
#: wortlaut verlaengert Absaetze und verschiebt Umbrueche).
CONTRACT_CASE = "contract"
LAYOUT_CASES = CASES + (CONTRACT_CASE,)
#: pk69f (A1182c P2-2/P2-3): alle 12 Kunden-PDF-Typen (wie KN3-B CUSTOMER_PDFS).
MAIN_DOCS = ("depotcheck", "advisory", "anlagestrategie", "kosten", "assetallocation", "kundeninformation",
             "backtest")
EXTRA_DOCS = ("vertrag", "risikoprofil", "protokoll", "contract-signoff", "portfolio")
_CACHE: dict[str, dict[str, bytes]] = {}
_FINAL_GATE: dict[str, dict] = {}
MIN_FILL = 0.25


def _legal(s, mandate):
    from services.recommendation_release_gate import mandate_tenant_id
    from tests.client_onboarding_fixture import ensure_test_legal_profile, satisfy_contract_layer

    ensure_test_legal_profile(s, mandate_tenant_id(s, mandate))
    satisfy_contract_layer(s, mandate)
    s.commit()


#: pk69e (A1182b P2-3/P2-5): Befunde der Layout-Sonde je Fall (tests/pdf_layout_probe).
_PROBE: dict[str, dict[str, list[str]]] = {}
#: Weitere Kunden-PDFs, die nur durch die Layout-Sonde laufen (Vertrag, Risikoprofil,
#: Protokoll, Contract-Signoff, Portfolio); sie stehen nicht in ``docs``, damit die
#: bestehenden Text-/Seitenpruefungen unveraendert bleiben.
_EXTRA: dict[str, dict[str, object]] = {}


def _render(session_factory, case: str, monkeypatch) -> dict[str, bytes]:  # noqa: F811
    if case in _CACHE:
        return _CACHE[case]
    from tests.pdf_layout_probe import layout_probe

    with layout_probe() as probe:
        docs = _render_docs(session_factory, case, monkeypatch)
    _PROBE[case] = {"headings": probe.page_end_headings(), "tables": probe.split_small_tables(),
                    "lone_rows": probe.lone_table_rows()}
    return docs


def _all_pdfs(case: str) -> dict[str, object]:
    """pk69f: alle Kunden-PDFs des Falls (Hauptteil und Extras; Extras als Bytes oder Status)."""
    return {**_CACHE[case], **_EXTRA.get(case, {})}


T_CLIENT = "2026-12-20T10:00:00.000Z"


def _conclude_contract(s, m, adv) -> dict:
    """pk69f (A1182c P2-3/P2-4): Vertragszustand ueber die regulaeren Pfade --
    Anlagestrategie final archiviert (mit Auslieferung unter dem Entscheid),
    Vertrag aus der Maske (Ort, Datum) final archiviert, danach unterschreibt
    der Kunde beide (wie der Kunden-Kanal es setzt; Temp-DB)."""
    import json as _json

    from sqlalchemy import text as _text

    from database import new_uuid
    from models.review import ContractDocument
    from routers.pdf_reports import get_anlagestrategie_pdf, get_vertrag_pdf
    from tests.client_onboarding_fixture import confirm_test_kyc

    confirm_test_kyc(s, m.client_id, actor_id=adv.id)  # finale Fassungen (sonst «vor Vertragsabschluss»)
    s.commit()
    get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=adv)
    created = "2026-12-20T09:00:00.000Z"
    s.add(ContractDocument(
        id=new_uuid(), mandate_id=m.id, document_type="Beratungsvertrag", title="Anlageberatungsvertrag",
        status="Entwurf", content_json=_json.dumps({"place": "Zürich", "vereinbarungs_datum": "2026-12-20"}),
        created_by=adv.id, created_at=created, updated_at=created,
    ))
    s.commit()
    response = get_vertrag_pdf(m.id, document_id=None, db=s, current_user=adv)
    contract_id = response.headers.get("X-Ares-Contract-Document-Id")
    assert contract_id, dict(response.headers)
    s.execute(_text(
        "UPDATE contract_documents SET signed_by_client = 1, signature_client_signed_at = :t, signed_by_advisor = 1,"
        " signature_client_document_sha256 = checksum_sha256,"
        " signed_at = :t, status = 'Unterzeichnet' WHERE mandate_id = :m AND deleted_at IS NULL"
        " AND (id = :c OR (document_type = 'Anlagestrategie' AND pdf_base64 IS NOT NULL))"),
        {"t": T_CLIENT, "m": m.id, "c": contract_id})
    s.commit()
    from routers.pdf_reports import _build_pdf_context

    ctx = _build_pdf_context(m, adv, s)
    return {"contract_id": contract_id, "contract_concluded": ctx.contract_concluded,
            "strategy_agreed": ctx.strategy_wording_agreed}


_CONTRACT_STATE: dict[str, dict] = {}


def _extra_customer_pdfs(s, m, adv) -> dict[str, object]:
    """pk69e: die uebrigen Kunden-PDFs (Status oder Bytes; nicht jedes ist in jedem
    Fixture-Zustand abrufbar -- dann zaehlt der Status, die Sonde laeuft trotzdem)."""
    from routers.pdf_reports import (
        get_contract_signoff_pdf, get_portfolio_pdf, get_protokoll_pdf, get_risikoprofil_pdf, get_vertrag_pdf,
    )

    out: dict[str, object] = {}
    calls = {
        "vertrag": lambda: get_vertrag_pdf(m.id, document_id=None, db=s, current_user=adv),
        "risikoprofil": lambda: get_risikoprofil_pdf(m.id, _request(), db=s, current_user=adv),
        "protokoll": lambda: get_protokoll_pdf(m.id, _request(), db=s, current_user=adv),
        "contract-signoff": lambda: get_contract_signoff_pdf(m.id, db=s, current_user=adv),
        "portfolio": lambda: get_portfolio_pdf(m.id, _request(), db=s, current_user=adv),
    }
    for name, call in calls.items():
        try:
            out[name] = call().body
        except Exception as exc:  # noqa: BLE001 - Status je Dokument, Pruefung im Test
            out[name] = f"{type(exc).__name__}: {str(exc)[:200]}"
    return out


def _render_docs(session_factory, case: str, monkeypatch) -> dict[str, bytes]:  # noqa: F811
    import config
    from routers.pdf_reports import (
        get_advisory_report_pdf, get_anlagestrategie_pdf, get_assetallocation_pdf, get_backtest_pdf,
        get_cost_disclosure_pdf, get_depotcheck_pdf, get_kundeninformation_pdf,
    )
    from services.advisory_report import compute_advisory_report
    from services.pdf.documents.advisory_report import render_advisory_report_pdf

    docs: dict[str, bytes] = {}
    with session_factory() as s:
        if case in ("foundation", CONTRACT_CASE):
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
            if case == CONTRACT_CASE:
                _CONTRACT_STATE[case] = _conclude_contract(s, m, adv)
            docs["advisory"] = get_advisory_report_pdf(m.id, request=_request(), db=s, current_user=adv).body
            docs["anlagestrategie"] = get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=adv).body
            docs["kosten"] = get_cost_disclosure_pdf(m.id, _request(), db=s, current_user=adv).body
            docs["assetallocation"] = get_assetallocation_pdf(m.id, db=s, current_user=adv).body
            docs["kundeninformation"] = get_kundeninformation_pdf(m.id, _request(), db=s, current_user=adv).body
            # H-350 A1: ohne Protokoll keine finale Fassung (fail-closed), der
            # Entwurf oben bleibt; mit Protokoll fliesst die Protokollseite.
            payload = compute_advisory_report(s, m, advisor=adv)
            _FINAL_GATE[case] = {"notice_before": payload["beratungsprotokoll"], "payload": payload}
            try:
                render_advisory_report_pdf(s, m, adv, watermark_mode="none")
            except Exception as exc:  # noqa: BLE001 - Pruefung im Test
                _FINAL_GATE[case]["error"] = exc
            # Codex-Protokollentscheid: ein Eintrag vor dieser Fassung (ohne Laufbindung)
            # ist kein Nachweis -- die Sperre bleibt.
            add_protocol_entry(s, m, adv, bind=False, entry_datetime="2020-01-06T10:00:00.000Z")
            _FINAL_GATE[case]["notice_stale"] = compute_advisory_report(s, m, advisor=adv)["beratungsprotokoll"]
            add_protocol_entry(s, m, adv)
            _FINAL_GATE[case]["notice_after"] = compute_advisory_report(s, m, advisor=adv)["beratungsprotokoll"]
            docs["advisory_final"] = render_advisory_report_pdf(s, m, adv, watermark_mode="none")
            # Gesperrt (H-294): kein Kundendokument -- also auch kein «Startkapital CHF 0».
            from core.reason_codes import DomainError

            monkeypatch.setattr(config.settings, "backtest_customer_release", False)
            with pytest.raises(DomainError):
                get_backtest_pdf(m.id, request=_request(), db=s, current_user=adv)
            # Freigegeben, aber ohne vollstaendige Jahresrenditen (leerer Backtest).
            monkeypatch.setattr(config.settings, "backtest_customer_release", True)
            docs["backtest"] = get_backtest_pdf(m.id, request=_request(), db=s, current_user=adv).body
            _EXTRA[case] = _extra_customer_pdfs(s, m, adv)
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
    light = False  # H-350 P3-3: aktuelle Fuellfarbe hell (Hintergrundbox)
    xobjects = (resources.get("/XObject") or {}) if resources else {}
    for operands, op in stream.operations:
        if op == b"q":
            stack.append((list(ctm), light))
        elif op == b"Q":
            ctm, light = stack.pop() if stack else (ctm, light)
        elif op in (b"g", b"rg", b"k", b"sc", b"scn"):
            light = _is_light(op, operands, light)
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
        elif op in (b"f", b"F", b"f*") and light:
            path = []  # helle Flaeche: zaehlt nicht, nur ihr Inhalt (Text, Bild)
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


#: Ab dieser Helligkeit ist eine Fuellung Hintergrund (Box, Zeilenband), keine Grafik.
LIGHT_FILL_LUMINANCE = 0.85


def _is_light(op, operands, current: bool) -> bool:
    try:
        values = [float(v) for v in operands if not hasattr(v, "startswith")]
    except (TypeError, ValueError):
        return current
    if op == b"g" or len(values) == 1:
        lum = values[0] if values else 0.0
    elif op == b"k" or len(values) == 4:
        c, m, y, k = values[:4]
        lum = 0.299 * (1 - c) * (1 - k) + 0.587 * (1 - m) * (1 - k) + 0.114 * (1 - y) * (1 - k)
    elif len(values) >= 3:
        r, g, b = values[:3]
        lum = 0.299 * r + 0.587 * g + 0.114 * b
    else:
        return current
    return lum >= LIGHT_FILL_LUMINANCE


def _fill(page) -> float:
    """Belegter Anteil der Hoehe zwischen Kopf (10 %) und Fuss (92 %):
    Vereinigung der Textzeilen und Zeichnungen (pypdf-Inhaltsstrom), ohne
    Wasserzeichen, seitenbreite Trennlinien und helle Hintergrundflaechen
    (H-350 P3-3: eine helle Box mit einer Zeile zaehlt als eine Zeile)."""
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


@pytest.mark.parametrize("case", LAYOUT_CASES)
def test_customer_pdfs_have_no_internal_texts(session_factory, case, monkeypatch):  # noqa: F811
    docs = _render(session_factory, case, monkeypatch)
    if case != "no_holdings":
        assert "Startkapital: nicht gerechnet" in " ".join("\n".join(_pages(docs["backtest"])).split())
    # pk69f (A1182c P2-2): auch Vertrag, Risikoprofil, Protokoll, Contract-Signoff, Portfolio.
    pdfs = {name: pdf for name, pdf in _all_pdfs(case).items() if isinstance(pdf, bytes)}
    hits = [
        f"{name} S.{index}: {hit}"
        for name, pdf in pdfs.items()
        for index, text in enumerate(_pages(pdf), start=1)
        for hit in forbidden_hits(text)
    ]
    # H-350 A3 (P2-2): eine Genauigkeit je Quote im selben Dokument.
    hits += [f"{name}: {hit}" for name, pdf in docs.items() for hit in dual_precision_hits(_pages(pdf))]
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
    # H-350 A2: das Pflichtset als Literal (nicht aus dem Modul gelesen).
    assert MANDATORY_IN_FINAL == {"beratungsprotokoll", "cost_disclosure"}
    assert {"beratungsprotokoll", "cost_disclosure"} <= final_ids
    assert "beratungsprotokoll" not in draft_ids
    assert {sid for sid, _t, _r in draft.omitted} >= {"beratungsprotokoll", "weiteres_vorgehen"}
    assert not ({sid for sid, _t, _r in final.omitted} & {"beratungsprotokoll", "cost_disclosure"})


@pytest.mark.parametrize("case", ("foundation", "mixed", "no_holdings"))
def test_depotcheck_every_page_has_a_header(session_factory, case, monkeypatch):  # noqa: F811
    pages = _pages(_render(session_factory, case, monkeypatch)["depotcheck"])
    for index, text in enumerate(pages[1:], start=2):  # Deckblatt ohne Banner
        assert "KUNDENDOSSIER" in text, f"S.{index} ohne Seitenkopf"


def test_shortfall_definition_once_in_anlagestrategie(session_factory, monkeypatch):  # noqa: F811
    flat = " ".join("\n".join(_pages(_render(session_factory, "foundation", monkeypatch)["anlagestrategie"])).split())
    definition = "Fehlbetrag ist die Differenz zwischen dem Zielbetrag und dem 25-%-Wert"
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
    """PK-06: keine Nullzeile. Seit H-333/H-342 liefert der Server die Anzeige
    ohne Nullkategorien; aeltere gespeicherte Bloecke ohne ``anzeige`` bleiben
    unveraendert wie gespeichert (test_h333_credit_quality_display)."""
    from services.depot_check import _credit_quality_block
    from services.pdf.components.depotcheck_soll import CREDIT_GROUP_ROWS, make_credit_quality_table

    amounts = {"a": 6000, "b": 4000}
    result = {"ist_bewertung_status": "vollstaendig", "total_advisory_wealth_rappen": 10000}
    block = _credit_quality_block(result, amounts, {}, {"a": "AAA", "b": "NR"}, 0)
    labels = [row[0] for row in make_credit_quality_table(block)._cellvalues[1:]]  # noqa: SLF001
    assert labels == [CREDIT_GROUP_ROWS[0][0], CREDIT_GROUP_ROWS[2][0]], labels


def test_currency_rows_without_any_share_are_dropped():
    from services.pdf.documents.advisory_report import _nonzero_row

    assert _nonzero_row({"ist_bps": 0, "soll_bps": 300})
    assert _nonzero_row({"ist_bps": None, "soll_bps": 0})  # unbekannt bleibt sichtbar
    assert not _nonzero_row({"ist_bps": 0, "soll_bps": 0})


# --- H-350 (Pruefung A1182): Auflagen A1-A5 ------------------------------------


@pytest.mark.parametrize("case", ("foundation", "mixed"))
def test_final_without_protocol_is_blocked_draft_stays(session_factory, case, monkeypatch):  # noqa: F811
    """A1 (FIDLEG Art. 15, fail-closed): ohne Protokoll keine finale Fassung --
    PDF-Renderer (Router-Pfad) wirft DomainError 409, die API meldet den
    Grund; der Entwurf entsteht. Mit Protokoll entsteht das Final."""
    from core.customer_terms import ADVISORY_FINAL_PROTOCOL_MISSING_MESSAGE
    from core.reason_codes import DomainError

    docs = _render(session_factory, case, monkeypatch)
    gate = _FINAL_GATE[case]
    error = gate.get("error")
    assert isinstance(error, DomainError), error
    assert error.reason_code == "ADVISORY_PROTOCOL_MISSING" and error.http_status == 409
    assert error.message == ADVISORY_FINAL_PROTOCOL_MISSING_MESSAGE
    assert not re.search(r"[A-Z]{3,}_[A-Z]", error.message)  # kein interner Code in der Meldung
    assert gate["notice_before"]["final_report_notice"] == ADVISORY_FINAL_PROTOCOL_MISSING_MESSAGE
    stale = gate["notice_stale"]
    assert stale["total_active"] == 1 and stale["bound_entries"] == 0, stale  # veraltet: kein Nachweis
    assert stale["final_report_notice"] == ADVISORY_FINAL_PROTOCOL_MISSING_MESSAGE
    assert gate["notice_after"]["final_report_notice"] is None
    assert gate["notice_after"]["bound_entries"] == 1 and gate["notice_after"]["bound_run_id"]
    assert docs["advisory"][:5] == b"%PDF-"  # Entwurf ohne Protokoll
    final = _flat("\n".join(_pages(docs["advisory_final"])))
    assert "Letzter Eintrag" in final and "Erstgespräch Anlagestrategie" in final
    assert "Sektion" in final and "ENTWURF" not in final


def test_final_report_toc_matches_pages_and_protocol_flows(session_factory, monkeypatch):  # noqa: F811
    """A1: im Final (mit Protokoll) stimmen Nummern und Inhaltsverzeichnis, und
    das Protokoll steht nicht allein auf einer Seite: die Eignungspruefung
    fliesst an (keine Fuellseite, H-350 A1/P2-3)."""
    pages = _pages(_render(session_factory, "foundation", monkeypatch)["advisory_final"])
    entries = _toc_entries(pages)
    assert [nr for nr, _t, _p in entries] == list(range(1, len(entries) + 1))
    by_title = {title: (nr, page) for nr, title, page in entries}
    nr, page = by_title["Beratungsprotokoll"]
    assert re.search(rf"Sektion\s*{nr}\s*Beratungsprotokoll", _flat(pages[page - 1]))
    assert by_title["Eignungsprüfung"] == (nr + 1, page)  # fliesst an das Protokoll an
    # H-350 A5: die Unterschrift steht nie allein -- der letzte Anhangpunkt
    # steht mit ihr auf derselben Seite.
    sig_page = next(_flat(p) for p in pages if "BESTÄTIGUNG & UNTERSCHRIFT" in _flat(p).upper())
    before_sig = sig_page.split("Ares Beratungsbericht", 2)[-1].upper().split("BESTÄTIGUNG & UNTERSCHRIFT")[0]
    assert re.search(r"[A-ZÄÖÜ][^:]{3,60}: \S", before_sig), sig_page[:300]


def test_stress_omission_names_the_concrete_reason(session_factory, monkeypatch):  # noqa: F811
    """A4 (P2-6): ohne Stress-Zahlen nennt der Anhang die nicht ausgewiesenen
    Szenarien mit den fehlenden Wechselkursen und die Kursregel."""
    from core.customer_terms import STRESS_FX_SINGLE_SOURCE_TEXT

    flat = _flat("\n".join(_pages(_render(session_factory, "foundation", monkeypatch)["advisory"])))
    match = re.search(r"Historische Stress-Szenarien: Nicht ausgewiesen: (.+?)\. Für diese Stresszeiträume "
                      r"fehlen die Wechselkurse nach CHF; ohne Umrechnung zeigt Ares keine Zahlen\.", flat)
    assert match, flat[-1500:]
    assert "Covid-Crash 2020" in match.group(1)
    assert STRESS_FX_SINGLE_SOURCE_TEXT in flat


def test_kundeninformation_names_the_revision_without_hash(session_factory, monkeypatch):  # noqa: F811
    """P3-4 / pk69c: die rechtlichen Angaben nennen die Revision, keinen Hash."""
    flat = _flat("\n".join(_pages(_render(session_factory, "foundation", monkeypatch)["kundeninformation"])))
    assert re.search(r"Rechtliche Angaben Revision \d+\b", flat), flat[-600:]
    assert not re.search(r"Rechtliche Angaben Revision \d+ · Prüfnummer", flat), flat[-600:]


def test_shortfall_definition_keeps_the_guarantee_clause(session_factory, monkeypatch):  # noqa: F811
    """P3-6: der Satzteil «eine Orientierungsgrösse und keine Garantie» ist zurück (einmal)."""
    flat = _flat("\n".join(_pages(_render(session_factory, "foundation", monkeypatch)["anlagestrategie"])))
    assert flat.count("Er ist eine Orientierungsgrösse und keine Garantie.") == 1


def test_anlagestrategie_shares_one_precision_and_sum_to_100(session_factory, monkeypatch):  # noqa: F811
    """A3 (P2-2): Vermögensübersicht mit 0.1 % wie die Grafik, Total 100.0 %."""
    flat = _flat("\n".join(_pages(_render(session_factory, "foundation", monkeypatch)["anlagestrategie"])))
    start = flat.index("Beratungsvermögen Betrag (CHF) Anteil")
    table = flat[start:flat.index("Total Beratungsvermögen", start) + 60]
    assert not re.search(r"\d+\.\d{2} %", table), table
    totals = [m for m in re.findall(r"Total (?:Liquidität|Obligationen|Aktien|Immobilien|Alternative Anlagen) "
                                    r"[\d']+ (\d+\.\d) %", table)]
    assert totals and sum(int(t.replace(".", "")) for t in totals) == 1000, totals
    assert re.search(r"Total Beratungsvermögen [\d']+ 100\.0 %", table)


@pytest.mark.parametrize("layout", ("onegroup_60", "onegroup_200", "spread_200"))
def test_many_positions_never_orphan_a_group_title(session_factory, layout, monkeypatch):  # noqa: F811
    """A5 (P2-5/P3-7): bei vielen Positionen steht ein Gruppentitel nie allein;
    jede Seite mit Positionen beginnt mit Titel und Spaltenkopf; keine Seite
    unter 25 % (ausser Deckblatt und letzter Seite)."""
    import copy

    from pypdf import PdfReader

    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload

    _render(session_factory, "foundation", monkeypatch)
    payload = copy.deepcopy(_FINAL_GATE["foundation"]["payload"])
    groups = payload["positionen"]["groups"]
    n = int(layout.rsplit("_", 1)[1])
    if layout.startswith("onegroup"):
        pool = [x for grp in groups for x in grp["positions"]]
        groups[0]["positions"] = [dict(pool[i % len(pool)], product_name=f"Position {i:03d}") for i in range(n)]
    else:
        for grp in groups:
            pool = grp["positions"]
            grp["positions"] = [dict(pool[i % len(pool)], product_name=f"P{i:03d} {pool[i % len(pool)]['product_name']}")
                                for i in range(n // len(groups))]
    pdf = render_advisory_report_pdf_from_payload(payload, watermark_mode="entwurf")
    reader = PdfReader(BytesIO(pdf))
    texts = [_flat(page.extract_text()) for page in reader.pages]
    labels = [str(g["label"]) for g in groups]
    title = re.compile(r"(" + "|".join(re.escape(lab) for lab in labels) + r") — \d+\.\d % · CHF [\d']+")
    pos_pages = [i for i, t in enumerate(texts) if re.search(r"Position ISIN Anteil Wert", t)]
    assert pos_pages
    for i in pos_pages:
        heads = [m.end() for m in title.finditer(texts[i])]
        assert heads, f"S.{i + 1}: Positionen ohne Gruppentitel"
        # nach jedem Titel folgt der Spaltenkopf (Titel nie allein)
        for end in heads:
            assert texts[i][end:end + 40].lstrip().startswith("Position ISIN Anteil Wert"), (i + 1, texts[i][end:end + 60])
    low = [f"S.{i + 1}: {_fill(reader.pages[i]):.0%}" for i in range(1, len(reader.pages) - 1)
           if _fill(reader.pages[i]) < MIN_FILL]
    assert not low, low


# --- G5 auf dem Integrationsstand (int4c x #1182): Depot-Check mit 200 Fremdtiteln ---


def test_depotcheck_200_external_titles_every_page_has_head_and_content(session_factory, monkeypatch):  # noqa: F811
    """H-332-Rest (NoteColumns/DeferredNotes) x PK-09-Seitenkopf: keine leere
    Folgeseite (nur Kopf), keine Seite ohne Kopf, keine Mittelseite unter 25 %."""
    from pypdf import PdfReader

    import config
    from routers.pdf_reports import get_depotcheck_pdf
    from tests.test_h306_dc_rechnung import _ext

    monkeypatch.setattr(config.settings, "backtest_customer_release", True)
    classes = [("Aktien", "CHF"), ("Aktien", "USD"), ("Obligationen", "CHF"), ("Obligationen", "EUR"),
               ("Immobilien", "CHF"), ("Alternative Anlagen", "CHF")]
    ext = [_ext(f"Fremdtitel {i:03d} Namenaktie Langname AG", classes[i % 6][0], classes[i % 6][1],
                5_000 + 37 * i, f"CH{i:09d}") for i in range(200)]
    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, ext)
        _snap, ana = _snapshot_and_analysis(s, m, adv)
        pdf = get_depotcheck_pdf(m.id, _request(), analysis_snapshot_id=ana["analysis_snapshot_id"],
                                 db=s, current_user=adv)
    pdf = getattr(pdf, "body", pdf)
    pages = PdfReader(BytesIO(pdf)).pages
    texts = [" ".join((p.extract_text() or "").split()) for p in pages]
    for index, text in enumerate(texts[1:], start=2):  # Deckblatt ohne Banner
        assert "KUNDENDOSSIER" in text, f"S.{index} ohne Seitenkopf"
    fills = [_fill(p) for p in pages]
    assert not [i for i, f in enumerate(fills[1:-1], start=2) if f < 0.25], fills


def test_not_for_signature_box_stays_inside_the_type_area(session_factory, monkeypatch):  # noqa: F811
    """int4c (H-353) Befund 1: der Kasten «Nicht zur Unterzeichnung» auf der
    letzten Seite des Beratungsberichts ragte links ueber den Rand. Sein Text
    beginnt nie links vom Fliesstext und endet innerhalb der Seite."""
    from pypdf import PdfReader

    pdf = _render(session_factory, "foundation", monkeypatch)["advisory"]
    page = PdfReader(BytesIO(pdf)).pages[-1]
    xs: dict[str, list[float]] = {"box": [], "body": []}

    def visit(text, _cm, tm, _font, _size):
        if text.strip():
            key = "box" if ("Nicht zur Unterzeichnung" in text or "unterzeichnet" in text) else "body"
            xs[key].append(float(tm[4]))

    page.extract_text(visitor_text=visit)
    assert xs["box"] and xs["body"], xs
    left_margin = min(xs["body"])
    assert min(xs["box"]) >= left_margin - 0.5, (xs["box"], left_margin)
    assert max(xs["box"]) < float(page.mediabox.width) - left_margin


def _fit_split(content, aH):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import Paragraph

    from services.pdf.fonts import FitOrFlow
    from services.pdf.styles import make_paragraph_styles

    unit = FitOrFlow(content, head=lambda: [Paragraph("KOPF", make_paragraph_styles()["body"])])
    unit.canv = Canvas(BytesIO())
    unit.wrap(400, aH)
    return unit.split(400, aH)


def test_fit_or_flow_opens_no_page_only_for_trailing_space():
    """int4c x #1182: bleibt nach dem passenden Teil nur Abstand uebrig, folgt
    keine Seite, die nur den Kopf traegt."""
    from reportlab.platypus import PageBreak, Paragraph, Spacer

    from services.pdf.styles import make_paragraph_styles

    body = make_paragraph_styles()["body"]
    parts = _fit_split([Paragraph("Inhalt " * 40, body), Spacer(1, 400)], 120)
    assert parts and not any(isinstance(p, PageBreak) for p in parts), parts


def test_fit_or_flow_keeps_deferred_note_part_without_new_page():
    """H-332 x PK-09: ``NoteColumns`` mit ``overflow`` legt den Rest ab
    (``DeferredNotes`` zeigt ihn spaeter) -- der passende Teil steht hier, keine
    Folgeseite mit Kopf fuer diesen Block."""
    from reportlab.platypus import PageBreak, Paragraph

    from services.pdf.components.stress_table import NoteColumns
    from services.pdf.styles import make_paragraph_styles

    overflow: list = []
    sections = [(f"Abschnitt {i}", [f"Punkt {i}.{k} mit etwas Text" for k in range(6)]) for i in range(8)]
    title = Paragraph("Hypothetische Szenarien", make_paragraph_styles()["body"])
    parts = _fit_split([title, NoteColumns(sections, overflow=overflow)], 150)
    assert overflow, "Rest wurde nicht abgelegt"
    assert parts and not any(isinstance(p, PageBreak) for p in parts), parts


# --- Codex H-355 / H-351 ---------------------------------------------------------


@pytest.mark.parametrize("case", ("foundation", "mixed"))
def test_position_table_never_ends_a_page_with_its_head(session_factory, case, monkeypatch):  # noqa: F811
    """C-H355-03: Codex-Probe (proof355.py rows) -- keine Seite des Beratungsberichts
    endet mit dem Tabellenkopf «Position ISIN Anteil Wert» ohne Datenzeile."""
    docs = _render(session_factory, case, monkeypatch)
    orphan = re.compile(r"Position\s+ISIN\s+Anteil\s+Wert\s*$")
    assert not orphan.search("Position\nISIN\nAnteil\nWert\nZeile 1")  # Positivkontrolle
    assert orphan.search("Alternative Anlagen\nPosition\nISIN\nAnteil\nWert\n")
    for name in ("advisory", "advisory_final"):
        hits = [i for i, text in enumerate(_pages(docs[name]), 1) if orphan.search(text or "")]
        assert not hits, (name, hits)


@pytest.mark.parametrize("case", ("foundation", "mixed"))
def test_cover_never_claims_a_conversation(session_factory, case, monkeypatch):  # noqa: F811
    """C-H355-05 (P1): kein Deckblatt behauptet ein Gespraech («mit Ihnen besprochen»);
    die Zeile ist neutral -- im Entwurf, im Final und in den Auszuegen gleich."""
    from services.pdf.components.static_texts import COVER_TAGLINE

    assert "besprochen" not in COVER_TAGLINE and "Grundlage für das Beratungsgespräch" in COVER_TAGLINE
    docs = _render(session_factory, case, monkeypatch)
    for name, pdf in docs.items():
        first = " ".join((_pages(pdf)[0] or "").split())
        assert "mit Ihnen besprochen" not in first, name
    for name in ("anlagestrategie", "backtest"):
        assert "Grundlage für das Beratungsgespräch" in " ".join(_pages(docs[name])[0].split()), name


def test_guard_catches_advisor_instructions_anywhere():
    """C-H351-06: der Text-Guard findet Arbeitsanweisungen im ganzen Dokument."""
    text = "Annahmen und Datenqualität - Keine vollständigen Jahresrenditen gepflegt — bitte Admin > Annual-Returns ausfüllen."
    names = {hit.split(":", 1)[0] for hit in forbidden_hits(text)}
    assert {"admin-path", "annual-returns", "fill-in-instruction", "please-instruction"} <= names
    for word in ("nachtragen", "neu berechnen", "finalisieren", "freigeben", "korrigieren", "ergänzen"):
        assert forbidden_hits(f"Werte {word}."), word
    assert not forbidden_hits("Für den gewählten Zeitraum fehlen vollständige Jahresrenditen.")


def test_bound_protocol_entries_follow_mandate_run_and_version():
    """Codex-Protokollentscheid (H-351/H-355): Nachweis an Lauf und Fassung gebunden;
    ein fremder oder veralteter Eintrag zaehlt nicht, ohne Lauf gibt es keinen."""
    from types import SimpleNamespace

    from services.advisory_log_service import count_bound_protocol_entries

    def db(*entries):
        rows = list(entries)
        result = SimpleNamespace(all=lambda: rows)
        result.order_by = lambda *_o: result  # pk69c: list_active_protocol_entries ordnet
        return SimpleNamespace(query=lambda *_a: SimpleNamespace(filter=lambda *_f: result))

    def entry(run=None, at=None, created="2026-12-29T09:00:00.000Z"):
        return SimpleNamespace(recommendation_run_id=run, entry_datetime=at, created_at=created)

    run = SimpleNamespace(id="run-b", created_at="2026-12-29T08:00:00.000000")
    count = lambda *e: count_bound_protocol_entries(db(*e), mandate_id="m", run=run)  # noqa: E731
    assert count(entry(run="run-b")) == 1                                  # an diesen Lauf gebunden
    assert count(entry(run="run-a")) == 0                                  # anderer Lauf (fremd)
    assert count(entry(at="2026-12-29T10:00:00.000Z")) == 1                # ohne Bindung, nach dem Lauf
    assert count(entry(at="2026-12-20T10:00:00.000Z")) == 0                # ohne Bindung, vor dem Lauf
    assert count(entry(at=None, created="2026-12-28T10:00:00.000Z")) == 0  # Erfassung vor dem Lauf
    assert count(entry(run="run-a"), entry(run="run-b"), entry(at="2026-12-29T11:00:00Z")) == 2
    assert count_bound_protocol_entries(db(entry(run="run-b")), mandate_id="m", run=None) == 0
    # Ohne Lauf ist die aktuelle Zielallokation die Fassung; eine Laufbindung zaehlt dann nie.
    ta = SimpleNamespace(created_at="2026-12-29T08:00:00.000Z")
    by_ta = lambda *e: count_bound_protocol_entries(db(*e), mandate_id="m", run=None, version=ta)  # noqa: E731
    assert by_ta(entry(at="2026-12-29T09:00:00.000Z")) == 1
    assert by_ta(entry(at="2026-12-28T09:00:00.000Z")) == 0
    assert by_ta(entry(run="run-b")) == 0


@pytest.mark.parametrize("protocol,allowed", [
    ({}, False), (None, False), ({"total_active": 3}, False), ({"total_active": 1, "latest_entry": {"id": "l"}}, False),
    ({"bound_entries": 0}, False), ({"bound_entries": "x"}, False), ({"bound_entries": 1}, True),
])
def test_final_gate_needs_a_bound_entry(protocol, allowed):
    """Eine Regel fuer PDF-Sperre, Payload-Hinweis und Kundenportal; aktive, aber
    ungebundene Eintraege geben die finale Fassung nicht frei."""
    from services.advisory_report import advisory_protocol_is_bound

    assert advisory_protocol_is_bound(protocol) is allowed



@pytest.mark.parametrize("ab", [
    {"data_pending": True, "note": "Vergleich offen — bitte Admin > Annual-Returns ausfüllen."},
    {"policy_a": {}, "policy_b": {}, "warnings": ["Keine vollständigen Jahresrenditen gepflegt — bitte Admin > Annual-Returns ausfüllen."],
     "note": "Werte fehlen. Strategie neu berechnen."},
])
def test_scenario_comparison_never_prints_stored_warnings_unfiltered(ab):
    """C-H351-06: gespeicherte Warntexte (Szenariovergleich im Beratungsbericht)
    erscheinen nur in der Kundenfassung, ohne Anweisung an den Berater."""
    from services.pdf.documents.advisory_report import _build_ab_backtest_flowables
    from services.pdf.components.advisory_palette import make_advisory_styles

    flow = _build_ab_backtest_flowables(ab, make_advisory_styles())
    text = " ".join(_flowable_text(f) for f in flow)
    assert "Admin" not in text and "ausfüllen" not in text and "neu berechnen" not in text, text
    assert not forbidden_hits(text), forbidden_hits(text)


def _flowable_text(flowable) -> str:
    texts = []
    for attr in ("text", "_text"):
        if isinstance(getattr(flowable, attr, None), str):
            texts.append(getattr(flowable, attr))
    for cell_row in getattr(flowable, "_cellvalues", None) or []:
        for cell in cell_row:
            items = cell if isinstance(cell, (list, tuple)) else [cell]
            texts.extend(_flowable_text(item) if not isinstance(item, str) else item for item in items)
    for child in getattr(flowable, "_content", None) or []:
        texts.append(_flowable_text(child))
    return " ".join(texts)


def test_position_groups_keep_title_head_first_row_and_total_at_every_start_height():
    """C-H355-03 (P2): Positionstabelle des Beratungsberichts bei jeder Starthoehe
    (0..248 mm): nie Gruppentitel/Spaltenkopf ohne Datenzeile am Seitenende, jede
    Seite mit Positionen traegt den Spaltenkopf, die letzte Gruppe mit einer Zeile
    steht mit dem Total auf derselben Seite (Codex-Probe proof355.py rows)."""
    import io

    from pypdf import PdfReader
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Spacer

    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import (
        MARGIN_LEFT, MARGIN_RIGHT, PAGE_SIZE, _build_positionen_flowables,
    )

    def pos(i, g):
        return {"product_name": f"Fonds {g}{i:02d}", "isin": f"CH00000{g}{i:04d}", "currency": "CHF",
                "provider": "Haus", "share_bps": 100, "market_value_rappen": 1_000_000}

    data = {"total_rappen": 100_000_000, "groups": [
        {"key": "aktien", "label": "Aktien", "share_bps": 6000, "total_rappen": 60_000_000,
         "positions": [pos(i, 1) for i in range(9)]},
        {"key": "alt", "label": "Alternative Anlagen", "share_bps": 4000, "total_rappen": 40_000_000,
         "positions": [pos(0, 2)]},
    ]}
    orphan = re.compile(r"Position\s+ISIN\s+Anteil\s+Wert\s*$")
    bad, splits = [], 0
    for gap in range(0, 250, 2):
        buf = io.BytesIO()
        SimpleDocTemplate(buf, pagesize=PAGE_SIZE, leftMargin=MARGIN_LEFT, rightMargin=MARGIN_RIGHT,
                          topMargin=20 * mm, bottomMargin=20 * mm).build(
            [Spacer(1, gap * mm), *_build_positionen_flowables(data, make_advisory_styles())])
        pages = [page.extract_text() or "" for page in PdfReader(io.BytesIO(buf.getvalue())).pages]
        splits += sum("CH00000" in text for text in pages) > 1
        for n, text in enumerate(pages):
            if orphan.search(text):
                bad.append((gap, n, "Kopf ohne Datenzeile"))
            if "CH00000" in text and not re.search(r"Position\s+ISIN\s+Anteil\s+Wert", text):
                bad.append((gap, n, "Positionen ohne Spaltenkopf"))
            if ("Total:" in text or "Alternative Anlagen" in text) and "Fonds 200" not in text:
                bad.append((gap, n, "Titel/Total ohne letzte Zeile"))
    assert splits > 10  # die Abtastung trifft wirklich Seitenumbrueche
    assert not bad, bad[:6]


@pytest.mark.parametrize("audit_hash,expected", [
    ("0123456789abcdef0123", "Dokument-Nr. 0123456789ab"), (None, ""), ("", ""), ("n/a", ""), ("N/A", ""),
])
def test_footer_shows_document_number_never_audit_or_placeholder(audit_hash, expected):
    """Codex H-355 (Zusatz): unten links «Dokument-Nr. <kurz>» (dieselbe Kennung wie
    bisher, rueckverfolgbar), nie «Audit:» und nie der Platzhalter «n/a»."""
    from datetime import date
    from types import SimpleNamespace

    from services.pdf.components.footer import make_footer_callback

    drawn: list[str] = []
    canvas = SimpleNamespace(
        getPageNumber=lambda: 1, saveState=lambda: None, restoreState=lambda: None, setFont=lambda *a: None,
        setFillColor=lambda *a: None, setStrokeColor=lambda *a: None, setLineWidth=lambda *a: None,
        line=lambda *a: None, setFillColorRGB=lambda *a: None,
        drawString=lambda x, y, t: drawn.append(t), drawRightString=lambda x, y, t: drawn.append(t),
        drawCentredString=lambda x, y, t: drawn.append(t))
    ctx = SimpleNamespace(audit_hash=audit_hash, report_date=date(2026, 12, 29), mandate_type="Anlageberatung",
                          decision_ref=None, watermark_mode="none", view_reason=None)
    make_footer_callback(ctx)(canvas, None)
    text = " ".join(drawn)
    assert "Audit" not in text and "n/a" not in text.casefold() and "Prüfnummer" not in text, text
    assert (expected in text) if expected else ("Dokument-Nr." not in text), text


@pytest.mark.parametrize("mandate_type", [None, "Vermögensverwaltung", "Anlageberatung", "Finanzplanung",
                                          "Reporting only", "unbekannt"])
def test_footer_disclaimer_claims_no_agreement(mandate_type):
    """Codex H-355 (Zusatz): die Fusszeile behauptet keine Vereinbarung und keinen
    Auftrag («der mit Ihnen vereinbarten Dienstleistung», «im Rahmen des …auftrags»)."""
    from jurisdictions.documents import default_documents
    from services.pdf.components.footer import footer_disclaimer_key

    text = default_documents().text(footer_disclaimer_key(mandate_type))
    assert text.startswith("Dieses Dokument dient der Information im Rahmen d"), text
    assert not re.search(r"vereinbart|[Aa]uftrag|besprochen|Dokumentation", text), text
    assert forbidden_hits(text) == []
    assert forbidden_hits("Dieses Dokument dient der Dokumentation der mit Ihnen vereinbarten Dienstleistung")
    assert forbidden_hits("Dieses Dokument dient der Dokumentation im Rahmen des Anlageberatungsauftrags")
    assert forbidden_hits("Audit: n/a")
    assert any(h.startswith("audit-placeholder:") for h in forbidden_hits("Dokument-Nr. n/a"))  # ohne «Audit:»
    assert any(h.startswith("conversation-claim:") for h in forbidden_hits("und mit Ihnen besprochen."))


def _x_spans(page) -> list[tuple[str, float, float]]:
    """pk69c (Pruefer H-358 F11): horizontale Lage jedes Elements einer Seite --
    Textanfang (x0) und Zeichnungen/Bilder (x0, x1), ohne Wasserzeichen."""
    from pypdf.generic import ContentStream

    spans: list[tuple[str, float, float]] = []

    def text_visitor(text, cm, tm, _font, _size):
        if text.strip() and text.strip() != "ENTWURF":
            x = _mul(tm, cm)[4]
            spans.append(("text " + text.strip()[:30], x, x))

    page.extract_text(visitor_text=text_visitor)

    def walk(contents, resources, ctm, depth=0):
        if contents is None or depth > 4:
            return
        stack, path = [], []
        xobjects = (resources.get("/XObject") or {}) if resources else {}
        for operands, op in ContentStream(contents, page.pdf).operations:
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
                    spans.append(("draw", min(p[0] for p in path), max(p[0] for p in path)))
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
                    walk(xo, xo.get("/Resources") or resources, _mul(matrix, ctm), depth + 1)
                else:
                    a, b = _pt(ctm, 0, 0), _pt(ctm, 1, 1)
                    spans.append(("image", min(a[0], b[0]), max(a[0], b[0])))

    walk(page.get_contents(), page.get("/Resources") or {}, [1, 0, 0, 1, 0, 0])
    return spans


def _type_area(name: str) -> tuple[float, float]:
    """(linker, rechter) Rand des Satzspiegels je Dokument."""
    if name.startswith("advisory"):
        from services.pdf.components.advisory_palette import MARGIN_LEFT, MARGIN_RIGHT
    else:
        from services.pdf.styles import MARGIN_LEFT, MARGIN_RIGHT
    return float(MARGIN_LEFT), float(MARGIN_RIGHT)


def type_area_violations(name: str, pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    left, right = _type_area(name)
    found = []
    for number, page in enumerate(PdfReader(BytesIO(pdf)).pages, 1):
        width = float(page.mediabox.width)
        for kind, x0, x1 in _x_spans(page):
            if x0 < left - 0.5 or (kind != "text" and not kind.startswith("text ") and x1 > width - right + 0.5):
                found.append(f"{name} S. {number}: {kind} x0={x0:.1f} x1={x1:.1f} (Rand {left:.1f}/{width - right:.1f})")
    return found


@pytest.mark.parametrize("case", CASES)
def test_no_element_outside_the_type_area(session_factory, case, monkeypatch):  # noqa: F811
    """pk69c (Pruefer H-358 F11): kein Text beginnt links vom Satzspiegel und
    keine Zeichnung ragt links oder rechts hinaus -- in allen Kunden-PDFs
    (Unterschriftsblock begann bei x = -3 pt, der Prognosefaecher ragte rechts
    17 pt ueber den Rand)."""
    docs = _render(session_factory, case, monkeypatch)
    found = [hit for name, pdf in docs.items() for hit in type_area_violations(name, pdf)]
    assert found == [], found[:10]


def test_type_area_check_catches_a_block_left_of_the_margin():
    """Selbsttest: der fruehere Unterschriftsblock (feste Breite PAGE_SIZE - 24 mm)
    im Rahmen des Beratungsberichts liegt links ausserhalb."""
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

    from services.pdf.components.advisory_palette import MARGIN_LEFT, MARGIN_RIGHT
    from services.pdf.styles import PAGE_SIZE, make_paragraph_styles

    def render(col_widths):
        buf = BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=PAGE_SIZE, leftMargin=MARGIN_LEFT, rightMargin=MARGIN_RIGHT)
        body = make_paragraph_styles()["body"]
        doc.build([Table([[Paragraph("Links", body), Paragraph("Rechts", body)]], colWidths=col_widths)])
        return buf.getvalue()

    old = (PAGE_SIZE[0] - 24 * mm) / 2 + 30 * mm
    assert type_area_violations("advisory", render([old, old]))
    assert type_area_violations("advisory", render(["50%", "50%"])) == []


# --- pk69c (Pruefer A1189b N8): kein Hinweis allein auf einer Seite --------------

#: Kopf- und Fusszone (mm) je Dokumentart; dazwischen liegt der Seiteninhalt.
_CHROME_MM = {"advisory": (20.0, 20.0), "standard": (12.0, 16.0)}
#: Hoechstens so viele Textzeilen ohne Tabelle/Grafik gelten als verwaiste Seite.
LONE_TEXT_MAX_LINES = 2
#: Begruendete Ausnahmen (Dokument, Seite) -- derzeit keine.
LONE_TEXT_EXCEPTIONS: dict[tuple[str, int], str] = {}


def _body_content(page, top: float, bottom: float) -> tuple[int, int]:
    """(Textzeilen, Zeichnungen/Bilder) im Inhaltsbereich einer Seite."""
    from pypdf.generic import ContentStream

    height = float(page.mediabox.height)
    lines: set[int] = set()

    def text_visitor(text, cm, tm, _font, _size):
        if text.strip() and text.strip() != "ENTWURF":
            y = _mul(tm, cm)[5]
            if bottom < y < height - top:
                lines.add(round(y))

    page.extract_text(visitor_text=text_visitor)
    marks = 0

    def inside(y: float) -> bool:
        return bottom < y < height - top

    def walk(contents, resources, ctm, depth=0):
        nonlocal marks
        if contents is None or depth > 4:
            return
        stack, path = [], []
        xobjects = (resources.get("/XObject") or {}) if resources else {}
        for operands, op in ContentStream(contents, page.pdf).operations:
            if op == b"q":
                stack.append(list(ctm))
            elif op == b"Q":
                ctm = stack.pop() if stack else ctm
            elif op == b"cm":
                ctm = _mul([float(v) for v in operands], ctm)
            elif op in (b"m", b"l", b"re"):
                path.append(_pt(ctm, float(operands[0]), float(operands[1]))[1])
            elif op in (b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"):
                marks += bool(path) and any(inside(y) for y in path)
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
                    walk(xo, xo.get("/Resources") or resources, _mul(matrix, ctm), depth + 1)
                else:
                    marks += inside(ctm[5])

    walk(page.get_contents(), page.get("/Resources") or {}, [1, 0, 0, 1, 0, 0])
    return len(lines), marks


def lone_text_pages(name: str, pdf: bytes) -> list[str]:
    """Seiten mit hoechstens LONE_TEXT_MAX_LINES Textzeilen und ohne Tabelle
    oder Grafik (ein verwaister Hinweis bzw. eine Fussnote)."""
    from pypdf import PdfReader

    top, bottom = (v * 72 / 25.4 for v in _CHROME_MM["advisory" if name.startswith("advisory") else "standard"])
    found = []
    for number, page in enumerate(PdfReader(BytesIO(pdf)).pages, 1):
        if (name, number) in LONE_TEXT_EXCEPTIONS:
            continue
        lines, marks = _body_content(page, top, bottom)
        if lines <= LONE_TEXT_MAX_LINES and marks == 0:
            text = " ".join((page.extract_text() or "").split())
            found.append(f"{name} S. {number}: {lines} Zeile(n) ohne Tabelle/Grafik: {text[:120]}")
    return found


@pytest.mark.parametrize("case", CASES)
def test_no_page_holds_only_a_stray_note(session_factory, case, monkeypatch):  # noqa: F811
    """pk69c (A1189b N8): keine Kunden-PDF-Seite traegt nur 1-2 Zeilen Text ohne
    Tabelle oder Grafik (Anlagestrategie S. 17 trug allein «Vergleich nicht
    gleichwertig …»). Ausnahmen nur begruendet in LONE_TEXT_EXCEPTIONS."""
    docs = _render(session_factory, case, monkeypatch)
    found = [hit for name, pdf in docs.items() for hit in lone_text_pages(name, pdf)]
    assert found == [], found[:10]


def test_lone_note_check_catches_a_note_alone_on_a_page():
    """Selbsttest: eine Seite mit nur einer Hinweiszeile wird gemeldet, eine
    Seite mit Tabelle und Hinweis nicht."""
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

    from services.pdf.styles import MARGIN_LEFT, MARGIN_RIGHT, PAGE_SIZE, make_paragraph_styles

    body = make_paragraph_styles()["body"]
    note = Paragraph("Vergleich nicht gleichwertig: heutiges Depot und Ares-Strategie vor Gebühren.", body)
    table = Table([["SOLL", "IST"], ["1", "2"]])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, "#94a3b8")]))
    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=PAGE_SIZE, leftMargin=MARGIN_LEFT, rightMargin=MARGIN_RIGHT).build(
        [table, Paragraph("Erläuterung zur Tabelle.", body), PageBreak(), note])
    found = lone_text_pages("anlagestrategie", buf.getvalue())
    assert len(found) == 1 and found[0].startswith("anlagestrategie S. 2:"), found


def test_comparison_note_stays_with_the_sollist_table():
    """A1189b N8: «Vergleich nicht gleichwertig …» steht auf derselben Seite
    wie der SOLL/IST-Vergleich, auch wenn dieser am Seitenende beginnt."""
    from datetime import date

    from pypdf import PdfReader

    from services.pdf.base import AnlagestrategieData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    label = "Vergleich nicht gleichwertig: heutiges Depot und Ares-Strategie vor Gebühren."
    ctx = PDFContext(mandate_name="Hans Muster", advisor_name="Anna Berater", report_date=date(2026, 12, 20))
    data = AnlagestrategieData(
        target_allocation_bps={"equities": 6000, "bonds": 3000, "real_estate": 500, "alternatives": 0,
                               "liquidity": 500},
        cma_expected_return_bps=485, cma_expected_vol_bps=1120, horizon_years=10,
        risk_profile_label="Wachstumsorientiert", risk_score_x10=75, mandate_number="M-100001",
        advisory_wealth_rappen=1_000_000_00, median_cagr_bps=650, max_drawdown_bps=1800, var_95_bps=900,
        target_median_end_rappen=250_000_00, target_p90_end_rappen=320_000_00,
        target_p10_end_rappen=190_000_00, current_median_end_rappen=210_000_00,
        current_p90_end_rappen=260_000_00, current_p10_end_rappen=170_000_00,
        current_annualized_return_p50_bps=420, target_volatility_1y_bps=1200, current_volatility_1y_bps=900,
        forecast_comparison_label=label,
    )
    pdf = ReportLabRenderer().render_anlagestrategie(ctx, data)
    pages = [" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages]
    with_note = [i for i, text in enumerate(pages) if "Vergleich nicht gleichwertig" in text]
    assert with_note, "Hinweis fehlt"
    assert all("SOLL/IST-VERGLEICH" in pages[i] for i in with_note), [pages[i][:200] for i in with_note]
    assert lone_text_pages("anlagestrategie", pdf) == []


# --- pk69d (Koordinator): Unterschriftsblock nie allein, Linien auf gleicher Hoehe ---

SIGNATURE_BLOCK_MARKERS = ("BESTÄTIGUNG & UNTERSCHRIFT", "Nicht zur Unterzeichnung")


#: Hoehe des Unterschriftsblocks ueber den Etiketten «Ort, Datum /»: Titel,
#: Bestaetigungstext (bis vier Zeilen) und 16 mm Platz fuer die Unterschrift.
SIGNATURE_BLOCK_HEIGHT_PT = 110.0


def _body_texts(page, top: float, bottom: float) -> list[tuple[float, str]]:
    height = float(page.mediabox.height)
    found: list[tuple[float, str]] = []

    def text_visitor(text, cm, tm, _font, _size):
        if text.strip() and text.strip() != "ENTWURF":
            y = _mul(tm, cm)[5]
            if bottom < y < height - top:
                found.append((y, text.strip()))

    page.extract_text(visitor_text=text_visitor)
    return found


def signature_alone_pages(name: str, pdf: bytes) -> list[str]:
    """Seiten, auf denen der Unterschriftsblock ohne den Absatz davor steht
    (nichts ueber dem Block), und Seiten mit Unterschriftsfeldern ohne den
    Titel des Blocks (Block von seinem Titel getrennt)."""
    from pypdf import PdfReader

    top, bottom = (v * 72 / 25.4 for v in _CHROME_MM["advisory" if name.startswith("advisory") else "standard"])
    found = []
    for number, page in enumerate(PdfReader(BytesIO(pdf)).pages, 1):
        texts = _body_texts(page, top, bottom)
        labels = [y for y, t in texts if t.startswith("Ort, Datum /")]
        boxes = [y for y, t in texts if t.startswith(SIGNATURE_BLOCK_MARKERS[1])]
        if labels:
            limit = max(labels) + SIGNATURE_BLOCK_HEIGHT_PT
        elif boxes:
            limit = max(boxes) + 2
        else:
            continue
        above = [t for y, t in texts if y > limit and SIGNATURE_BLOCK_MARKERS[0] not in t.upper()]
        if not above:
            found.append(f"{name} S. {number}: Unterschriftsblock allein auf der Seite")
            continue
        text = page.extract_text() or ""
        if labels and SIGNATURE_BLOCK_MARKERS[0] not in text.upper():
            found.append(f"{name} S. {number}: Unterschriftsfelder ohne ihren Titel")
    return found


@pytest.mark.parametrize("case", CASES)
def test_signature_block_never_stands_alone(session_factory, case, monkeypatch):  # noqa: F811
    """pk69d: kein Kunden-PDF beginnt eine Seite mit dem Unterschriftsblock."""
    docs = _render(session_factory, case, monkeypatch)
    found = [hit for name, pdf in docs.items() for hit in signature_alone_pages(name, pdf)]
    assert found == [], found


def _signature_doc(bind: bool) -> bytes:
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    from services.pdf.components.unterschrift import append_signature_block, make_unterschrift_section
    from services.pdf.styles import MARGIN_LEFT, MARGIN_RIGHT, PAGE_SIZE, make_paragraph_styles

    body = make_paragraph_styles()["body"]
    frame_height = PAGE_SIZE[1] - 2 * 72  # SimpleDocTemplate: 1 inch oben und unten
    story = [Spacer(1, frame_height - 40 * mm), Paragraph("Letzter Absatz vor der Unterschrift.", body),
             Spacer(1, 6 * mm)]
    block = make_unterschrift_section()
    if bind:
        append_signature_block(story, block)
    else:
        story.extend(block)
    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=PAGE_SIZE, leftMargin=MARGIN_LEFT, rightMargin=MARGIN_RIGHT).build(story)
    del mm
    return buf.getvalue()


def test_signature_check_and_binding_selftest():
    """Selbsttest: ungebunden rutscht der Block allein auf die Folgeseite (wird
    gemeldet); mit append_signature_block kommt der letzte Absatz mit."""
    assert signature_alone_pages("anlagestrategie", _signature_doc(bind=False))
    assert signature_alone_pages("anlagestrategie", _signature_doc(bind=True)) == []


def _horizontal_lines(page, min_length: float = 60.0) -> list[tuple[float, float, float]]:
    """Gestrichene waagrechte Linien (y, x0, x1) einer Seite."""
    from pypdf.generic import ContentStream

    lines: list[tuple[float, float, float]] = []

    def walk(contents, resources, ctm, depth=0):
        if contents is None or depth > 4:
            return
        stack, path = [], []
        xobjects = (resources.get("/XObject") or {}) if resources else {}
        for operands, op in ContentStream(contents, page.pdf).operations:
            if op == b"q":
                stack.append(list(ctm))
            elif op == b"Q":
                ctm = stack.pop() if stack else ctm
            elif op == b"cm":
                ctm = _mul([float(v) for v in operands], ctm)
            elif op in (b"m", b"l"):
                path.append(_pt(ctm, float(operands[0]), float(operands[1])))
            elif op in (b"S", b"s"):
                if len(path) == 2 and abs(path[0][1] - path[1][1]) < 0.01 \
                        and abs(path[1][0] - path[0][0]) >= min_length:
                    lines.append((path[0][1], min(p[0] for p in path), max(p[0] for p in path)))
                path = []
            elif op in (b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"n", b"re"):
                path = [] if op != b"re" else path
            elif op == b"Do":
                xo = xobjects.get(operands[0])
                if xo is not None and xo.get_object().get("/Subtype") == "/Form":
                    xo = xo.get_object()
                    matrix = [float(v) for v in xo.get("/Matrix", [1, 0, 0, 1, 0, 0])]
                    walk(xo, xo.get("/Resources") or resources, _mul(matrix, ctm), depth + 1)

    walk(page.get_contents(), page.get("/Resources") or {}, [1, 0, 0, 1, 0, 0])
    return lines


def _signature_line_heights(pdf: bytes) -> list[float]:
    """y der beiden Unterschriftslinien (Seite mit «Ort, Datum /»): die zwei
    Linien unmittelbar ueber den Etiketten."""
    from pypdf import PdfReader

    for page in PdfReader(BytesIO(pdf)).pages:
        labels: list[float] = []

        def visitor(text, cm, tm, _font, _size):
            if text.strip().startswith("Ort, Datum /"):
                labels.append(_mul(tm, cm)[5])

        page.extract_text(visitor_text=visitor)
        if labels:
            label_y = max(labels)
            near = [y for y, _x0, _x1 in _horizontal_lines(page) if 0 < y - label_y < 20]
            return sorted(near)
    return []


def test_signature_lines_lie_on_the_same_height():
    """pk69d (KI S. 3): verschieden lange Bestaetigungstexte -- die beiden
    Unterschriftslinien liegen trotzdem auf derselben Hoehe (+-0.5 pt)."""
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.components.unterschrift import make_unterschrift_section
    from services.pdf.styles import MARGIN_LEFT, MARGIN_RIGHT, PAGE_SIZE

    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=PAGE_SIZE, leftMargin=MARGIN_LEFT, rightMargin=MARGIN_RIGHT).build(
        make_unterschrift_section(
            client_confirm_text="Ich bestätige, diese Kundeninformation vor Abschluss des Vertrags erhalten "
                                "zu haben, und habe die Unterlagen gelesen und verstanden.",
            advisor_confirm_text="Übergeben durch:"))
    heights = _signature_line_heights(buf.getvalue())
    assert len(heights) == 2, heights
    assert abs(heights[0] - heights[1]) <= 0.5, heights


@pytest.mark.parametrize("case", CASES)
def test_customer_signature_lines_lie_on_the_same_height(session_factory, case, monkeypatch):  # noqa: F811
    """pk69d: in jedem Kunden-PDF mit Unterschriftsfeldern liegen beide Linien
    auf derselben Hoehe (+-0.5 pt); die Kundeninformation hat immer welche."""
    docs = _render(session_factory, case, monkeypatch)
    checked, bad = [], []
    for name, pdf in docs.items():
        heights = _signature_line_heights(pdf)
        if not heights:
            continue
        checked.append(name)
        if len(heights) != 2 or abs(heights[0] - heights[1]) > 0.5:
            bad.append((name, heights))
    assert "kundeninformation" in checked or case == "no_holdings", checked  # no_holdings: ohne Felder
    assert bad == [], bad


# ---------------------------------------------------------------------------
# pk69e (A1182b P2-3/P2-5): allgemeine Layout-Regeln fuer alle Kunden-PDFs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", LAYOUT_CASES)
def test_no_customer_pdf_page_ends_with_a_heading(session_factory, case, monkeypatch):  # noqa: F811
    """Keine Seite eines Kunden-PDFs endet mit einer Ueberschrift (Vertrag S. 1,
    Risikoprofil S. 2, Contract-Signoff S. 4 «PORTFOLIOAUSRICHTUNG» vorher)."""
    _render(session_factory, case, monkeypatch)
    assert _PROBE[case]["headings"] == [], _PROBE[case]["headings"][:10]


@pytest.mark.parametrize("case", LAYOUT_CASES)
def test_small_tables_are_never_split(session_factory, case, monkeypatch):  # noqa: F811
    """Tabellen mit hoechstens drei Datenzeilen werden nie geteilt (Depot-Check
    «Vermögensverwaltungskosten heute und vorgeschlagen» stand 1/1)."""
    _render(session_factory, case, monkeypatch)
    assert _PROBE[case]["tables"] == [], _PROBE[case]["tables"][:10]


@pytest.mark.parametrize("case", ("foundation", "mixed", CONTRACT_CASE))
def test_extra_customer_pdfs_render_and_hold_no_stray_page(session_factory, case, monkeypatch):  # noqa: F811
    """Vertrag, Risikoprofil, Protokoll, Contract-Signoff und Portfolio laufen
    durch die Sonde; was rendert, hat keine verwaiste Seite. pk69f (A1182c
    P2-3): ALLE 12 Typen rendern -- ein still ausgefallener Typ ist rot."""
    _render(session_factory, case, monkeypatch)
    pdfs = _all_pdfs(case)
    missing = {name: pdfs.get(name, "nicht gerendert") for name in MAIN_DOCS + EXTRA_DOCS
               if not isinstance(pdfs.get(name), bytes)}
    assert missing == {}, missing
    rendered = {name: pdf for name, pdf in _EXTRA[case].items() if isinstance(pdf, bytes)}
    found = [hit for name, pdf in rendered.items() for hit in lone_text_pages(name, pdf)]
    assert found == [], found[:10]


@pytest.mark.parametrize("case", LAYOUT_CASES)
def test_no_table_leaves_a_single_row_at_a_page_break(session_factory, case, monkeypatch):  # noqa: F811
    """pk69f (A1182c P2-3): eine umbrechende Tabelle traegt auf jeder Seite
    mindestens zwei Datenzeilen (nie Kopf + eine Zeile am Seitenende)."""
    _render(session_factory, case, monkeypatch)
    assert _PROBE[case]["lone_rows"] == [], _PROBE[case]["lone_rows"][:10]


@pytest.mark.parametrize("case", ("foundation", "mixed"))
def test_no_contract_wording_in_any_pdf_without_client_signature(session_factory, case, monkeypatch):  # noqa: F811
    """pk69f (A1182c P2-2): ohne Kundenunterschrift steht in keinem der 12
    Kunden-PDFs Vertrags- oder Vereinbarungswortlaut."""
    _render(session_factory, case, monkeypatch)
    pdfs = {name: pdf for name, pdf in _all_pdfs(case).items() if isinstance(pdf, bytes)}
    assert set(MAIN_DOCS + EXTRA_DOCS) <= set(pdfs), sorted(pdfs)
    hits = [f"{name} S.{index}: {hit}" for name, pdf in pdfs.items()
            for index, text in enumerate(_pages(pdf), start=1) for hit in contract_claim_hits(text)]
    assert hits == [], "\n".join(hits[:20])


def test_contract_case_is_a_real_contract_state(session_factory, monkeypatch):  # noqa: F811
    """pk69f: Positivkontrolle -- im Vertragszustand ist der Vertrag vom Kunden
    unterschrieben, final (Unterschriftsfelder) und archiviert, und der
    Vertragswortlaut erscheint. Die «vereinbarte Strategie» bleibt hier aus:
    sie braucht zusaetzlich die unterschriebene Fassung unter einem
    versiegelten Beratungsentscheid, den dieser Layout-Fall nicht hat (geprueft
    in test_pk69e_a1182b mit der CCX-Fixture und in G5 ueber die echte Route)."""
    _render(session_factory, CONTRACT_CASE, monkeypatch)
    state = _CONTRACT_STATE[CONTRACT_CASE]
    assert state["contract_concluded"] and not state["strategy_agreed"], state
    pdfs = _all_pdfs(CONTRACT_CASE)
    vertrag = " ".join(" ".join(_pages(pdfs["vertrag"])).split())
    assert "Ort, Datum / Klient/in" in vertrag and "Nicht zur Unterzeichnung" not in vertrag
    strategy = " ".join(" ".join(_pages(pdfs["anlagestrategie"])).split())
    assert contract_claim_hits(strategy), "Vertragswortlaut fehlt im Vertragszustand"


def test_depotcheck_without_simulation_has_no_page_for_one_line(session_factory, monkeypatch):  # noqa: F811
    """Ohne historische Simulation steht der Hinweis unter den Kosten (vorher eine
    Seite mit Kopf und einer einzigen Zeile, Depot-Check S. 11)."""
    docs = _render(session_factory, "foundation", monkeypatch)
    pages = _pages(docs["depotcheck"])
    perf = [i for i, text in enumerate(pages, 1) if "PERFORMANCEVERGLEICH" in text.upper()]
    assert perf, "Abschnitt Performancevergleich fehlt"
    for number in perf:
        body = " ".join(pages[number - 1].split())
        assert "Kosten" in body, (number, body[:400])


def test_layout_probe_catches_heading_at_page_end_and_split_small_table():
    """Selbsttest der Sonde: eine Ueberschrift am Seitenende und eine geteilte
    Zwei-Zeilen-Tabelle werden gemeldet; mit keepWithNext/KeepTogether nicht."""
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table

    from services.pdf.styles import PAGE_SIZE, make_paragraph_styles
    from tests.pdf_layout_probe import layout_probe

    styles = make_paragraph_styles()
    body = styles["body"]
    height = PAGE_SIZE[1] - 2 * 72 - 12  # Rahmenhoehe von SimpleDocTemplate (Raender 1 Zoll, Innenabstand)

    def build(flowables):
        with layout_probe() as probe:
            SimpleDocTemplate(BytesIO(), pagesize=PAGE_SIZE).build(flowables)
        return probe

    filler = lambda h: Spacer(1, height - h)  # noqa: E731
    head = Paragraph("PORTFOLIOAUSRICHTUNG", styles["section_title"])
    head.__dict__["keepWithNext"] = 0  # wie vor pk69e
    bad = build([filler(40), head, Paragraph("Text " * 400, body)])
    assert bad.page_end_headings() and "PORTFOLIOAUSRICHTUNG" in bad.page_end_headings()[0]
    from services.pdf.styles import heading_style

    good = build([filler(40), Paragraph("PORTFOLIOAUSRICHTUNG", heading_style()),
                  Paragraph("Text " * 400, body)])
    assert good.page_end_headings() == []
    rows = [["Seite", "Satz"], ["Heute", "1 %"], ["Strategie", "0.75 %"]]
    split = build([filler(40), Table(rows, repeatRows=1)])
    assert split.split_small_tables(), "geteilte Zwei-Zeilen-Tabelle nicht erkannt"
    kept = build([filler(40), KeepTogether([Table(rows, repeatRows=1)])])
    assert kept.split_small_tables() == []


@pytest.mark.parametrize("rows", (1, 8, 14, 40))
@pytest.mark.parametrize("room", (40, 60, 120))
def test_layout_probe_catches_a_single_row_at_the_page_end(rows, room):
    """pk69f (A1182c P2-3): Selbsttest mit 1, 8, 14 und 40 Datenzeilen hinter
    einem Fueller (Raum am Seitenende 40/60/120 pt). Eine gewoehnliche Tabelle
    laesst bei 40 pt Kopf + eine Zeile stehen -- die Sonde meldet es; die
    Kopf-haltende Tabelle der Kunden-PDFs (HeadKeepingTable) nie."""
    from reportlab.platypus import SimpleDocTemplate, Spacer, Table

    from services.pdf.fonts import HeadKeepingTable
    from services.pdf.styles import PAGE_SIZE
    from tests.pdf_layout_probe import layout_probe

    height = PAGE_SIZE[1] - 2 * 72 - 12
    data = [["Position", "Betrag"]] + [[f"Zeile {i}", f"{i * 100}"] for i in range(1, rows + 1)]

    def build(table_cls):
        with layout_probe() as probe:
            SimpleDocTemplate(BytesIO(), pagesize=PAGE_SIZE).build(
                [Spacer(1, height - room), table_cls(data, repeatRows=1)])
        return probe.lone_table_rows()

    plain = build(Table)
    if rows > 3 and room == 40:
        assert plain and "Seitenende mit 1 Datenzeile" in plain[0], plain
    assert build(HeadKeepingTable) == []


def test_layout_probe_reads_repeat_rows_as_tuple():
    """pk69f (A1182c P3-10): ``repeatRows`` als Folge von Zeilenindizes."""
    from reportlab.platypus import Table

    from tests.pdf_layout_probe import _data_rows

    table = Table([["Kopf"], ["Unterkopf"], ["a"], ["b"]], repeatRows=(0, 1))
    assert _data_rows(table) == 2
