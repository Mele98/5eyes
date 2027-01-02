"""pk69i: Nachtrag zur Pruefung A1182f (H-397) auf PR #1182.

P2-A  Rollenbegriffe aus EINER Quelle (``core.customer_terms.mandate_role_texts``):
      eine Vermoegensverwaltung zeigt nie «Beratungsvermögen», «Berater» ...
      (Live-Waechter ueber alle Kunden-PDFs: test_livetest_kn3_b_customer_pdf_guard).
P2-B  EINE Bandregel und EIN SOLL-Text je Anlageklasse im Dokument (Render-Tests
      Beratungsbericht und Beratungsentscheid; toetet M12 am Render, nicht am Quelltext).
P3    Schreibsperre nach dem Neulesen frei (P3-12), neue Fassung nach reiner
      Parteiaenderung (P3-11), Fuss-Disclaimer im Archiv-Hash (P3-14), Kasten der
      Bandabweichung auf der naechsten Inhaltsseite (Persona C), App «wie
      vereinbart» nach der PDF-Nachweisregel, App-Aktionsname gleich Servertext,
      Hinweis nicht im Fehlerfeld.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_allocation_input_staleness_surfaces import session  # noqa: F401
from tests.test_h306_dc_rechnung import session_factory  # noqa: F401
from tests.test_pk69e_a1182b import _client_signs, _doc, world  # noqa: F401
from tests.test_pk69f_a1182c import _vertrag
from tests.test_pk69g_a1182d import _archive_bytes, _client_esign, _form
from tests.test_pk69h_a1182e import _archived, _heads, _rename_client, w  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"
PCT_LINE = re.compile(r"^-?\d+\.\d %$")
CLASSES = ("Aktien", "Obligationen", "Liquidität")
THIRDS = {"equities": 3333, "bonds": 3333, "liquidity": 3334}


def _pages(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    return [page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages]


def soll_texts_per_class(page_texts: list[str], labels=CLASSES) -> dict[str, set[str]]:
    """Je Anlageklasse alle angezeigten Zielquoten: Klassenname am Zeilenanfang, danach
    (optional «IST x %», optional «SOLL») die erste Prozentangabe mit einer
    Nachkommastelle («SOLL 33.3 %» im Balken, «33.3 %» in Tabellen). Bandbreiten
    («28.3 % – 38.4 %») und IST zaehlen nicht. Unabhaengig davon, ob der
    Textextraktor die Zellen einer Zeile auf eine oder mehrere Zeilen legt
    (pypdf 6: je Zelle eine Zeile, pypdf 7.4.2 in CI: eine Zeile je Tabellenzeile)."""
    found: dict[str, set[str]] = {label: set() for label in labels}
    names = "|".join(re.escape(label) for label in labels)
    pattern = re.compile(r"(?m)^(" + names + r")[ \t]*\n?[ \t]*(?:IST\s+-?\d+\.\d %\s+)?(?:SOLL\s+)?"
                         r"(-?\d+\.\d %)(?!\s*[–-]\s*\d)")
    for page in page_texts:
        text = "\n".join(line.strip() for line in page.splitlines())
        for match in pattern.finditer(text):
            found[match.group(1)].add(match.group(2))
    return found


def test_soll_text_reader_positive_and_negative_controls():
    # pypdf 6 (je Zelle eine Zeile)
    assert soll_texts_per_class(["Aktien\nIST  25.0 %\nSOLL 33.3 %\nAktien\n33.4 %\n28.3 % – 38.4 %"]) == {
        "Aktien": {"33.3 %", "33.4 %"}, "Obligationen": set(), "Liquidität": set()}
    # pypdf 7.4.2 (eine Zeile je Tabellenzeile) -- Layout der CI
    assert soll_texts_per_class(["Aktien IST  25.0 %\nSOLL 33.3 %\nAktien 33.4 % 28.3 % – 38.4 %"]) == {
        "Aktien": {"33.3 %", "33.4 %"}, "Obligationen": set(), "Liquidität": set()}
    assert soll_texts_per_class(["Aktien\nAktien Schweiz\n29.2 %"])["Aktien"] == set()
    assert soll_texts_per_class(["Aktien Schweiz 29.2 %"])["Aktien"] == set()
    assert soll_texts_per_class(["Aktien 28.3 % – 38.4 %"])["Aktien"] == set()


# ------------------------------------------------------------------ P2-B (Render)
def _report_payload(targets=THIRDS) -> dict:
    from tests.test_advisory_report_pdf import _make_minimal_payload

    payload = _make_minimal_payload()
    for item in payload["asset_allocation"]["items"]:
        bps = targets[item["key"]]
        item.update(soll_bps=bps, band_min_bps=bps - 500, band_max_bps=bps + 500)
    for block in payload["building_blocks"]["blocks"]:
        bps = targets[block["key"]]
        block.update(target_bps=bps, band_min_bps=bps - 500, band_max_bps=bps + 500)
    return payload


def test_report_shows_one_soll_text_per_asset_class():
    """Beratungsbericht: Sektion 7 (Balken) und Sektion 12 (Bausteine) zeigen je
    Klasse dieselbe Zielquote (apportioniert: 33.3 / 33.3 / 33.4 %). Vorher zeigte
    Sektion 12 «33.3 %» fuer die Liquiditaet, der Balken «33.4 %» (M12)."""
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload

    pages = _pages(render_advisory_report_pdf_from_payload(_report_payload()))
    found = soll_texts_per_class(pages)
    assert found == {"Aktien": {"33.3 %"}, "Obligationen": {"33.3 %"}, "Liquidität": {"33.4 %"}}, found
    # Positivkontrolle: beide Stellen wurden gelesen.
    joined = "\n".join(pages)
    assert "SOLL 33.4 %" in joined and "Bausteine der Anlagestrategie" in joined


def _signoff(targets=None, **over):
    from services.pdf.base import ContractSignoffData
    from tests.test_band_deviation_reason_required import DEVIATION, GOOD_REASON

    data = dict(
        mandate_number="M-PK69I-01", advisory_wealth_rappen=500_000_00, risk_profile_label="Wachstumsorientiert",
        target_allocation_bps=targets or {"equities": 8000, "bonds": 1500, "liquidity": 500},
        bucket_bands_bps={"equities": (7600, 8500)}, band_house_deviations=[DEVIATION],
        band_house_profile="Wachstumsorientiert", band_deviation_reason=GOOD_REASON,
        consultation_summary=[{"date": "02.01.2027", "topic": "Jahresgespräch (fiktiv)",
                               "documentation": "Kein Handlungsbedarf"}],
        final_recommendation="Strategische Soll-Allokation mit Titelauswahl aus dem Produktuniversum")
    data.update(over)
    return ContractSignoffData(**data)


def _render_signoff(data, mandate_type="Anlageberatung") -> list[str]:
    import dataclasses

    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_band_deviation_reason_required import _ctx

    ctx = dataclasses.replace(_ctx(), mandate_type=mandate_type)
    return _pages(ReportLabRenderer().render_contract_signoff(ctx, data))


def test_signoff_shows_one_soll_text_per_asset_class():
    """Beratungsentscheid: Balken, Tabelle und Abweichungskasten -- je Klasse ein
    SOLL-Text (apportioniert)."""
    pages = _render_signoff(_signoff(targets=dict(THIRDS), bucket_bands_bps={}, band_house_deviations=[]))
    found = soll_texts_per_class(pages)
    assert found == {"Aktien": {"33.3 %"}, "Obligationen": {"33.3 %"}, "Liquidität": {"33.4 %"}}, found


def test_band_deviation_box_uses_the_band_rule_of_the_table():
    """Kasten der Bandabweichung: dieselbe Bandregel wie die Bandtabelle (Aussen-
    rundung, band_pct_texts) -- 7626..8474 bps zeigen 76.2 % – 84.8 % (vorher
    kaufmaennisch gerundet 76.3 % – 84.7 %: das Band wirkte enger als vereinbart)."""
    from services.pdf.components.band_deviation import _band

    deviation = {"bucket": "equities", "mandate_min_bps": 7626, "mandate_max_bps": 8474}
    assert _band(deviation, "mandate_min_bps", "mandate_max_bps", {"equities": "80.0 %"}, {"equities": 8000}) \
        == "76.2 % – 84.8 %"


def test_liquidity_quota_keeps_the_shown_target_and_adds_the_exact_value():
    """Compliance-Satz: dieselbe Zielquote wie die Tabellen (hier 3.0 % fuer 305 bp
    bei 3333/3333/3334-Apportionierung); stimmt das Grenzwort damit nicht sichtbar,
    steht der exakte Wert dabei (Lehre H-351), nie ein anderer Tabellentext."""
    from services.pdf.components.compliance_audit import _customer_quota_text

    assert _customer_quota_text(305, 300, "3.0 %") == (
        "Liquiditätsquote der Strategie: 3.0 % (exakt 3.05 %, über der üblichen Obergrenze von 3.00 %). ")
    assert _customer_quota_text(306, 300, "3.1 %") == (
        "Liquiditätsquote der Strategie: 3.1 % (über der üblichen Obergrenze von 3.0 %). ")


# ------------------------------------------------------------------ P2-B (Waechter)
_FORMATTER_CALL = re.compile(r"\b(\w*pct\w*|fmtPct|formatBpsPercent|fmtBpsPct)\(", re.IGNORECASE)
_BAND_ARG = re.compile(r"band_?(?:min|max)|(?:min|max)_bps|bandM(?:in|ax)")
#: Formatierer der einen Regel selbst bzw. exakte 2-Stellen-Formatierer (mit Grund).
BAND_FORMAT_ALLOWED = {
    "band_pct_texts", "band_ist_texts", "bandPctTexts", "bandIstTexts",  # die Regel
    # Validierungsmeldungen mit exakten Werten (2 Stellen, f"{bps / 100:.2f}"):
    ("services/manual_target_allocation.py", "_pct"),
    ("services/portfolio_engine_house_matrix.py", "_band_pct"),
}


def _call_args(src: str, start: int) -> str:
    depth, i = 1, start
    while i < len(src) and depth:
        depth += {"(": 1, ")": -1}.get(src[i], 0)
        i += 1
    return src[start:i - 1]


def band_format_hits(rel: str, src: str) -> list[str]:
    """Bandgrenzen, die ein Formatierer ausserhalb der einen Regel setzt (ausser
    exakt mit 2 Stellen)."""
    hits = []
    for match in _FORMATTER_CALL.finditer(src):
        name = match.group(1)
        if name in BAND_FORMAT_ALLOWED or (rel, name) in BAND_FORMAT_ALLOWED or name.startswith("def"):
            continue
        if src[max(0, match.start() - 4):match.start()].endswith("def "):
            continue
        args = _call_args(src, match.end())
        if not _BAND_ARG.search(args) or re.search(r"decimals\s*=\s*2|,\s*2\s*$", args):
            continue
        hits.append(f"{name}({args[:80]})")
    return hits


def _band_sources():
    files = [p for p in (BACKEND / "services").rglob("*.py")] + list((BACKEND / "routers").glob("*.py"))
    files += [p for p in FRONTEND.glob("*.js") if p.name != "presentation-rounding.js"]
    for path in files:
        if path.name == "presentation_rounding.py":
            continue
        rel = path.relative_to(BACKEND).as_posix() if BACKEND in path.parents else path.name
        yield rel, path.read_text(encoding="utf-8", errors="replace")


def test_band_format_guard_positive_and_negative_controls():
    assert band_format_hits("x.py", "f'{_pct(deviation.get(\"mandate_min_bps\"))}'")  # band_deviation vor pk69i
    assert band_format_hits("x.js", "var bandMaxPct = fmtPct(bucket.band_max_bps, 1);")  # App vor pk69i
    assert band_format_hits("x.js", "'Band '+formatBpsPercent(liveDrift.band_min_bps||0)")
    assert band_format_hits("x.js", "fmtPct(v.min_bps,2)") == []  # exakt
    assert band_format_hits("x.py", "band_pct_texts(shown, t, b['band_min_bps'], b['band_max_bps'])") == []
    assert band_format_hits("x.py", "format_bps_as_pct(v.get('range_min_bps'), decimals=2)") == []


def test_no_band_limit_is_formatted_outside_the_one_band_rule():
    offenders = {rel: hits for rel, src in _band_sources() if (hits := band_format_hits(rel, src))}
    assert offenders == {}


# ------------------------------------------------------------------ P2-A (Texte)
@pytest.mark.parametrize("mandate_type", ["Vermögensverwaltung", "Anlageberatung"])
def test_mandate_dependent_texts_carry_no_term_of_the_other_type(mandate_type):
    """Texte, die pk69i auf die eine Quelle umgestellt hat, je Mandatstyp."""
    from core.customer_terms import mandate_role_terms_of_other_type, mandate_role_texts, signature_texts
    from services.cost_disclosure import zero_strategy_base_cost_note
    from services.pdf.components.static_texts import cover_tagline, disclaimer_paragraphs
    from services.pdf.documents.backtest import index_method_text, index_start_text
    from core.customer_terms import _SIGNATURE_CLIENT_TEXTS as _SIGNATURE_DOCUMENTS
    from services.risk_profile_signoff import METHOD_LABELS, method_label
    from tests.test_livetest_kn3_b_customer_pdf_guard import role_term_hits

    roles = mandate_role_texts(mandate_type)
    texts = [cover_tagline(mandate_type), zero_strategy_base_cost_note(mandate_type),
             index_start_text(mandate_type), index_method_text(mandate_type), roles["wealth_total_label"],
             " ".join(" ".join(signature_texts(doc, mandate_type)) for doc in _SIGNATURE_DOCUMENTS)]
    texts += disclaimer_paragraphs(mandate_type, "CH")
    texts += [method_label(m, mandate_type) for m in METHOD_LABELS]
    from routers.pdf_reports import _build_depotcheck_qualitative_assessment, _format_portfolio_orientation
    texts += [roles["advisor_person_label"], _format_portfolio_orientation(None, mandate_type)]
    strategy = SimpleNamespace(risk_profile_label="Ausgewogen", target_allocation_bps={"equities": 10000})
    texts += [_build_depotcheck_qualitative_assessment(strategy=strategy, positions=[], soll_hhi={"x": 9000},
                                                       mandate_type=mandate_type)]
    assert mandate_role_terms_of_other_type(mandate_type), "Positivkontrolle: es gibt fremde Begriffe"
    offenders = {t[:60]: role_term_hits(t, mandate_type) for t in texts if role_term_hits(t, mandate_type)}
    assert offenders == {}
    if mandate_type == "Vermögensverwaltung":
        assert roles["wealth_total_label"] == "Total Verwaltetes Vermögen"
        assert "Beratungsvermögen" not in " ".join(texts)


def test_vv_tables_and_cost_texts_name_the_managed_wealth():
    """Kostenausweis, Kostentabelle und Vermoegensuebersicht einer
    Vermoegensverwaltung (gerendert, Text)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.components.kostenausweis import _total_row
    from services.pdf.components.saa_bar_table import make_saa_bar_table
    from services.pdf.components.advisory_palette import make_advisory_styles
    from tests.test_livetest_kn3_b_customer_pdf_guard import role_term_hits

    styles = make_advisory_styles()
    row = _total_row("Total", 50, 100_00, styles, strong=True, wealth_object="das verwaltete Vermögen")
    flowables = [cell for cell in row if hasattr(cell, "wrap")]
    table = make_saa_bar_table({"equities": 6000, "bonds": 4000}, advisory_wealth_rappen=500_000_00,
                               mandate_type="Vermögensverwaltung")
    flowables.extend(table if isinstance(table, list) else [table])
    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build(flowables)
    flat = " ".join(_pages(buf.getvalue()))
    assert "Verwaltetes Vermögen" in flat or "verwaltete Vermögen" in flat, flat[:400]
    assert role_term_hits(flat, "Vermögensverwaltung") == [], flat[:400]


# ------------------------------------------------------------------ P3 Persona C
def test_band_deviation_box_is_placed_on_a_content_page_never_alone():
    """Persona C: der Kasten steht unter der Tabelle, sonst auf der naechsten
    Inhaltsseite; nie allein auf einer eigenen Seite (vorher: Abstand doppelt,
    passte um 7 pt nicht, eigene Seite 7)."""
    from tests.test_band_deviation_reason_required import HEADING

    pages = _render_signoff(_signoff(sub_allocations=[
        {"asset_class": "equities", "sub_asset_class": n, "target_bps": b, "target_amount_rappen": b * 5000,
         "product_count": 1} for n, b in (("Aktien Schweiz", 3600), ("Aktien Global", 3200),
                                          ("Aktien Europa", 800), ("Aktien EM", 400))]))
    with_box = [i for i, page in enumerate(pages) if HEADING in page and "Rahmen des Risikoprofils" in page]
    assert len(with_box) == 1, with_box
    assert "Bandbreiten ausserhalb des Risikoprofils" not in "\n".join(pages)  # keine eigene Seite
    assert "Subanlageklassen und Ausrichtung" in pages[with_box[0]] or \
        "Zielallokation und Bandbreiten" in pages[with_box[0]] or \
        "Beratungsinhalt und Empfehlung" in pages[with_box[0]], pages[with_box[0]][:400]


# ------------------------------------------------------------------ P3-12
def test_other_writer_waits_only_briefly_after_the_reread(w):  # noqa: F811
    """Kettenplatz belegt -> IntegrityError -> Neulesen: danach ist die
    SQLite-Schreibsperre frei, auch wenn der Abruf (Session) noch laeuft. Ein
    zweiter Schreiber mit 3 s busy_timeout kommt sofort durch (vorher: wartete
    bis zum Ende des Requests bzw. «database is locked»)."""
    import sqlite3

    from services.document_archive import archive_generated_pdf

    pdf = b"%PDF-1.4 Protokoll P3-12"
    first = archive_generated_pdf(w["s"], mandate_id=w["m"].id, document_type="Protokoll", title="Protokoll",
                                  pdf_bytes=pdf, content_hash=hashlib.sha256(pdf).hexdigest(),
                                  current_user=w["adv"])
    w["s"].commit()
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import attach_sqlite_pragmas, build_connect_args

    url = str(w["s"].get_bind().url)
    engine = create_engine(url, connect_args=build_connect_args(database_url=url))
    attach_sqlite_pragmas(engine)
    other = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        other_pdf = b"%PDF-1.4 Protokoll P3-12 gleichzeitig"
        got = archive_generated_pdf(other, mandate_id=w["m"].id, document_type="Protokoll", title="Protokoll",
                                    pdf_bytes=other_pdf, content_hash=hashlib.sha256(other_pdf).hexdigest(),
                                    current_user=w["adv"], head=None)  # Kopf veraltet gelesen: Platz «root» belegt
        assert str(got.id) == str(first.id)  # der bestehende Kopf
        db_file = engine.url.database
        con = sqlite3.connect(db_file, timeout=3)
        try:
            started = time.monotonic()
            con.execute("UPDATE mandates SET updated_at = updated_at WHERE id = ?", (str(w["m"].id),))
            con.commit()
            waited = time.monotonic() - started
        finally:
            con.close()
        assert waited < 1.0, waited
    finally:
        other.close()
        engine.dispose()
    assert [r[0] for r in _archived(w, "Protokoll")] == [str(first.id)]


# ------------------------------------------------------------------ P3-11
def test_new_version_after_a_pure_party_change_creates_v2(w):  # noqa: F811
    """Unterschrieben, nur Parteiangaben geaendert: ohne Wunsch die Archivbytes
    (historische Wahrheit); mit ``neue_fassung`` eine neue Fassung v2 mit dem
    neuen Namen (neu zu unterschreiben)."""
    from routers.pdf_reports import get_vertrag_pdf

    form = _form(w)
    v1 = _vertrag(w, document_id=form).headers["X-Ares-Contract-Document-Id"]
    _client_esign(w, v1)
    _rename_client(w, "Neuname-Fiktiv")
    again = _vertrag(w, document_id=form)
    assert again.headers["X-Ares-Contract-Document-Id"] == v1 and again.body == _archive_bytes(w, v1)
    fresh = get_vertrag_pdf(w["m"].id, document_id=form, neue_fassung=True, db=w["s"], current_user=w["adv"])
    v2 = fresh.headers["X-Ares-Contract-Document-Id"]
    rows = _archived(w)
    assert v2 != v1 and [r[0] for r in rows] == [v1, v2] and rows[1][1] == 2 and rows[1][2] == v1
    assert _heads(w) == [v2]
    assert fresh.headers.get("X-Ares-Contract-New-Version") == "true"
    from tests.test_pk69f_a1182c import _flat

    assert "Neuname-Fiktiv" in _flat(fresh.body)


# ------------------------------------------------------------------ P3-14
def test_archive_hash_covers_the_footer_disclaimer_not_date_or_number():
    import dataclasses
    import datetime as _dt
    import inspect

    import routers.pdf_reports as pdf_reports
    from services.document_archive import CONTRACT_ARCHIVE_EXCLUDED_RENDERED, contract_archive_hash
    from services.pdf.base import VertragData
    from services.pdf.components.footer import footer_disclaimer_text
    from tests.test_band_deviation_reason_required import _ctx

    ctx, data = _ctx(), VertragData(mandate_number="M-1")
    disclaimer = footer_disclaimer_text(ctx)
    base = contract_archive_hash(data, "Anlageberatung", ctx, footer_disclaimer=disclaimer)
    # Datum und Dokument-Nr. bewusst nicht im Hash (Grund in der Konstante).
    assert set(CONTRACT_ARCHIVE_EXCLUDED_RENDERED) == {"report_date", "audit_hash", "generated_at"}
    assert contract_archive_hash(data, "Anlageberatung", dataclasses.replace(
        ctx, report_date=_dt.date(2030, 1, 1), audit_hash="anders"), footer_disclaimer=disclaimer) == base
    assert contract_archive_hash(data, "Anlageberatung", ctx,
                                 footer_disclaimer=disclaimer + " Geaendert.") != base
    # Der Vertrag rechnet mit dem gerenderten Fuss (derselben Funktion wie der Fuss).
    src = inspect.getsource(pdf_reports.get_vertrag_pdf)
    assert "footer_disclaimer=ReportLabRenderer.footer_disclaimer(ctx)" in src
    from services.pdf.reportlab_renderer import ReportLabRenderer

    assert ReportLabRenderer.footer_disclaimer(ctx) == disclaimer


# ------------------------------------------------------------------ P3 App «wie vereinbart»
def test_app_and_pdf_read_the_one_agreement_rule(world, monkeypatch):  # noqa: F811
    """App (Strategie-Antwort ``strategy_wording_agreed``) und PDF-Kontext lesen
    ``contract_and_strategy_wording``; mit einem freigegebenen Entscheid dieser
    Fassung und unterschriebener Strategie «vereinbart», sonst neutral."""
    import routers.allocation as allocation
    import routers.pdf_reports as pdf_reports
    import services.recommendation_release_gate as gate

    s, m, adv = world["s"], world["m"], world["adv"]
    assert allocation._strategy_wording_agreed(s, m) is False
    ok = SimpleNamespace(ok=True, target_allocation_id=world["ta"], envelope_hash=world["eh"])
    assert gate.contract_and_strategy_wording(s, m.id, ok) == (False, False)
    _doc(s, m, adv, client=1, at="2027-01-02T09:00:00.000Z")
    _client_signs(s, world["strategy"])
    assert gate.contract_and_strategy_wording(s, m.id, ok) == (True, True)
    assert gate.contract_and_strategy_wording(s, m.id, None) == (True, False)
    # Beide Leser gehen durch dieselbe Funktion.
    calls = []
    monkeypatch.setattr(allocation, "contract_and_strategy_wording",
                        lambda db, mid, d: calls.append("app") or (True, True))
    monkeypatch.setattr(pdf_reports, "contract_and_strategy_wording",
                        lambda db, mid, d: calls.append("pdf") or (True, True))
    assert allocation._strategy_wording_agreed(s, m) is True
    ctx = pdf_reports._build_pdf_context(m, adv, s, document="Anlagestrategie")
    assert ctx.strategy_agreed is True and calls == ["app", "pdf"]
    # Die Strategie-Antwort der App traegt das Feld (Endpoint, nicht nur Helfer).
    response = allocation.get_current_allocation_payload(m.id, db=s, current_user=adv)
    body = response if isinstance(response, dict) else json.loads(response.body)
    assert body["strategy_wording_agreed"] is True, sorted(body)[:20]
    monkeypatch.setattr(allocation, "contract_and_strategy_wording", lambda db, mid, d: (True, False))
    response = allocation.get_current_allocation_payload(m.id, db=s, current_user=adv)
    body = response if isinstance(response, dict) else json.loads(response.body)
    assert body["strategy_wording_agreed"] is False


def test_app_headlines_use_the_evidence_flag():
    """App «wie vereinbart» nur mit dem Server-Nachweis (AresAgreed in
    document-versions.js); der Monolith hat keine eigene Behauptung mehr."""
    if shutil.which("node") is None:
        pytest.skip("node not available")
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    for claim in ("wie vereinbart", "im vereinbarten Band", "der vereinbarten Bandbreite", "der vereinbarten Strategie"):
        assert claim not in main, claim
    assert main.count("AresAgreed(allocation)") >= 4
    script = r"""
global.window = global; global.document = {readyState: 'complete', getElementById: () => null};
require(process.argv[1]);
console.log(JSON.stringify([AresAgreed({strategy_wording_agreed: true}).head, AresAgreed({}).head,
  AresAgreed(null).band, AresAgreed({strategy_wording_agreed: 'true'}).advice]));
"""
    proc = subprocess.run(["node", "-e", script, str(FRONTEND / "document-versions.js")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == ["Ihre Strategie entwickelt sich wie vereinbart",
                                       "Ihre Strategie entwickelt sich im Rahmen der Zielallokation",
                                       "Band dieser Strategie", "Unsere Empfehlung entspricht weiterhin der Zielallokation"]
    schema = (BACKEND / "schemas" / "allocation.py").read_text(encoding="utf-8")
    assert "strategy_wording_agreed: bool = False" in schema


# ------------------------------------------------------------------ P3 document-versions.js
def test_app_new_version_label_equals_the_server_texts():
    """Gleichheitstest: Aktionsname in der App (document-versions.js und
    advice-contract.js) = NEW_VERSION_ACTION_LABEL = «...» in den Servertexten."""
    from core import customer_terms as ct

    src = (FRONTEND / "document-versions.js").read_text(encoding="utf-8")
    label = re.search(r"var NEW_VERSION_LABEL = '([^']+)';", src).group(1)
    assert label == ct.NEW_VERSION_ACTION_LABEL
    for name in ("CONTRACT_SIGNED_CONTENT_CHANGED_TEXT", "DOCUMENT_SIGNED_CONTENT_CHANGED_TEXT",
                 "CONTRACT_LEGACY_UNVERIFIABLE_TEXT", "CONTRACT_PARTIES_CHANGED_TEXT"):
        quoted = re.findall(r"«([^»]+)»", getattr(ct, name))
        assert quoted == [ct.NEW_VERSION_ACTION_LABEL], (name, quoted)
    contract = (FRONTEND / "advice-contract.js").read_text(encoding="utf-8")
    assert re.findall(r"'(Neue Fassung[^']*)'", contract) == [ct.NEW_VERSION_ACTION_LABEL]


def test_server_notice_is_shown_as_a_notice_not_as_an_error():
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = r"""
const made = [];
const err = {parentNode: {insertBefore: (n) => made.push(n)}, nextSibling: null};
global.window = global;
global.document = {readyState: 'complete', getElementById: (id) => id === 'ac-error' ? err : (made.find(n => n.id === id) || null),
  createElement: () => ({style: {}, setAttribute(k, v){ this[k] = v; }})};
require(process.argv[1]);
const shown = [], st = {nv: null};
const hdr = (h) => ({headers: {get: (k) => h[k] || null}});
global.AresDocVersions.showNotice(hdr({'X-Ares-Contract-Notice': encodeURIComponent('Angaben geändert')}),
  (id, t, c) => shown.push([id, t, c]), st, 'doc-1');
const nvAfterNotice = st.nv;
global.AresDocVersions.showNotice(hdr({'X-Ares-Contract-Signed': 'true', 'X-Ares-Contract-Parties-Changed': 'true'}),
  (id, t, c) => shown.push([id, t, c]), st, 'doc-1');
console.log(JSON.stringify([shown, nvAfterNotice, st.nv, made.length, made[0] && made[0].role]));
"""
    proc = subprocess.run(["node", "-e", script, str(FRONTEND / "document-versions.js")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == [
        [["ac-notice", "Angaben geändert", "var(--warn)"], ["ac-notice", "", "var(--warn)"]], None, "doc-1", 1, "status"]
    contract = (FRONTEND / "advice-contract.js").read_text(encoding="utf-8")
    assert "AresDocVersions.showNotice(res, show, state, docRef)" in contract


def test_report_compliance_sentence_uses_the_table_text_of_the_same_quantity():
    """Beratungsbericht, gerendert: Liquiditaet 3334 bp -> Sektion 12 «33.4 %» und
    der Compliance-Satz nennt dieselbe Zahl (gleiche Groesse, gleicher Text)."""
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload

    payload = _report_payload({"equities": 3333, "bonds": 3333, "liquidity": 3334})
    payload["liquidity_cascade"] = {"stage": "emergency", "liquidity_bps": 3334, "hard_cap_bps": 300,
                                    "warning_required": True}
    flat = " ".join(" ".join(_pages(render_advisory_report_pdf_from_payload(payload))).split())
    assert "Liquiditätsquote der Strategie: 33.4 % (über der üblichen Obergrenze von 3.0 %)" in flat, \
        re.findall(r"Liquiditätsquote der Strategie: [^)]*\)", flat)
    # Andere Groesse (Kaskade != Strategie-Block): eigener Text.
    payload["liquidity_cascade"]["liquidity_bps"] = 900
    flat = " ".join(" ".join(_pages(render_advisory_report_pdf_from_payload(payload))).split())
    assert "Liquiditätsquote der Strategie: 9.0 % (über der üblichen Obergrenze von 3.0 %)" in flat


# ------------------------------------------------------------------ #1197 (pk33e): ein Sachverhalt einmal
STALE_NOTE = "Hinweis: Soll-Allokation basiert auf einem früheren, nicht mehr aktuellen Risikoprofil. Strategie neu berechnen."


def _stale_payload() -> dict:
    payload = _report_payload()
    for key, text_field in (("asset_allocation", "anmerkungen"), ("risikowaehrungen", "erklaerung"),
                            ("branchen", "analyse")):
        payload[key].update({"target_allocation_stale": True, "soll_ausgeblendet": True,
                             "staleness_hinweis": STALE_NOTE, text_field: STALE_NOTE})
    payload["building_blocks"].update({"target_allocation_stale": True, "soll_ausgeblendet": True,
                                       "staleness_hinweis": STALE_NOTE})
    return payload


def test_stale_allocation_note_appears_once_at_the_start_of_the_report():
    """Der Veraltet-Hinweis steht im gerenderten Beratungsbericht genau einmal,
    in der Ausgangslage vor den Zahlen; die Sektionen tragen nur den Verweis
    (vorher viermal: Sektionen Asset Allocation, Risikowaehrungen, Branchen,
    Bausteine)."""
    from services.pdf.documents.advisory_report import (
        STALE_TARGETS_HIDDEN_TEXT, STALE_TARGETS_REFERENCE_TEXT, render_advisory_report_pdf_from_payload,
    )

    from core.customer_terms import stale_note_text

    pages = [" ".join(p.split()) for p in _pages(render_advisory_report_pdf_from_payload(_stale_payload()))]
    flat = " ".join(pages)
    note = stale_note_text(STALE_NOTE)  # ein Praefix: «Achtung:» ersetzt «Hinweis:»
    assert flat.count(note) == 1 and flat.count("Achtung: " + note) == 1, flat.count(note)
    assert "Achtung: Hinweis" not in flat
    assert flat.count(STALE_TARGETS_HIDDEN_TEXT) == 1
    first = next(i for i, p in enumerate(pages) if note in p)
    assert "Ausgangslage" in pages[first], pages[first][:300]
    assert flat.count(STALE_TARGETS_REFERENCE_TEXT) == 4, flat.count(STALE_TARGETS_REFERENCE_TEXT)
    # Ohne Staleness: kein Hinweis, kein Verweis.
    clean = " ".join(_pages(render_advisory_report_pdf_from_payload(_report_payload())))
    assert STALE_TARGETS_REFERENCE_TEXT not in " ".join(clean.split()) and "Achtung:" not in clean


def test_stale_note_once_in_the_report_of_a_real_payload(session):  # noqa: F811
    """Echte Aggregation (compute_advisory_report, veraltete Inputs): der Satz steht
    im gerenderten Bericht genau einmal."""
    import tests.test_allocation_input_staleness_surfaces as stale
    from services.advisory_report import compute_advisory_report
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload
    from tests.advisory_protocol_fixture import add_protocol_entry

    adv, mandate = stale._seed(session)
    stale._reduce_largest_position(session, mandate)
    add_protocol_entry(session, mandate, adv)
    from core.customer_terms import (STALE_PROJECTIONS_REFERENCE_TEXT, STALE_TARGETS_HIDDEN_TEXT,
                                     STALE_TARGETS_REFERENCE_TEXT, stale_note_text)

    payload = compute_advisory_report(session, mandate, advisor=adv)
    raw = " ".join(str(payload["building_blocks"]["staleness_hinweis"] or "").split())
    assert raw.startswith("Hinweis: ") and payload["building_blocks"]["soll_ausgeblendet"] is True
    note = stale_note_text(raw)
    assert payload["projection_gate"]["status"] == "stale"  # Positivkontrolle: Gate ausgeblendet
    flat = " ".join(" ".join(_pages(render_advisory_report_pdf_from_payload(payload))).split())
    # A1197e (H-400 P3 «Offen 1»): einmal, ein Praefix, keine zweite «Achtung»-Zeile.
    assert flat.count(note) == 1, (flat.count(note), note)
    assert flat.count("Achtung: " + note) == 1
    assert "Achtung: Hinweis" not in flat and "Hinweis: Soll-Allokation" not in flat
    assert flat.count("Achtung:") == 1, flat.count("Achtung:")
    assert flat.count(STALE_TARGETS_HIDDEN_TEXT) == 1
    # Alle weiteren Stellen desselben Sachverhalts: nur der Verweis.
    assert "Soll-Allokation veraltet – Projektionen ausgeblendet" not in flat
    assert "Vermoegen, Cashflows oder Ziele" not in flat
    assert flat.count("Soll-Allokation ist veraltet") == 1, flat.count("Soll-Allokation ist veraltet")
    assert flat.count(STALE_TARGETS_REFERENCE_TEXT) >= 4 and STALE_PROJECTIONS_REFERENCE_TEXT in flat


def test_stale_note_text_keeps_exactly_one_prefix():
    from core.customer_terms import STALE_TARGETS_FALLBACK_TEXT, stale_note_text

    assert stale_note_text("Hinweis: Soll-Allokation ist veraltet: X.") == "Soll-Allokation ist veraltet: X."
    assert stale_note_text("Achtung: Hinweis:  Soll-Allokation ist veraltet.") == "Soll-Allokation ist veraltet."
    assert stale_note_text("Soll-Allokation ist veraltet.") == "Soll-Allokation ist veraltet."
    assert stale_note_text("") == STALE_TARGETS_FALLBACK_TEXT
