"""H-350 (Pruefung A1182 zu PR #1182): Auflagen A1-A5, P2 und P3 ohne Datenbank.

Die Render-Pruefungen mit der Temp-DB (Final ohne/mit Protokoll, Fuellgrad
aller Kunden-PDFs, viele Positionen, Stress-Grund im Anhang) stehen in
``test_pk69_customer_pdf_layout.py``; hier die Regeln selbst:

* A1: Sperre der finalen Fassung ohne Protokoll im PDF-Renderer und im
  Kundenportal (gleiche Regel), Entwurf erlaubt;
* A2: Pflichtset des Final als Literal (Mutant «ohne Protokoll» wird rot);
* A3: Kundentitel aus ``customer_terms`` in PDF und Reporting-App, eine
  Genauigkeit je Quote (Liquiditaetsquote, Vermögensübersicht), Grenzwort aus
  ungerundeten Werten, Waechter fuer doppelte Genauigkeit;
* A4: konkreter Stress-Grund aus dem gegliederten Hinweis;
* A5: Abstand vor fliessenden Abschnitten, Eignungsbox ohne Leerzeile;
* P3: Silbentrennung statt stummem Wortbruch, 2-%-Reserve, satzweise
  Kundenfassung von Hinweisen, Fuellmessung ohne helle Boxen.
"""
from __future__ import annotations

import json
import re
import sys
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPORTING = BACKEND.parent / "ares-desktop" / "frontend" / "reporting" / "src"
for _p in (BACKEND, BACKEND / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _minimal_payload() -> dict:
    from tests.test_advisory_report_pdf import _make_minimal_payload

    return _make_minimal_payload()


# --- A1 / A2 -------------------------------------------------------------------


def test_final_pdf_without_protocol_is_blocked_and_the_draft_renders():
    from core.customer_terms import ADVISORY_FINAL_PROTOCOL_MISSING_MESSAGE
    from core.reason_codes import DomainError
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload

    payload = _minimal_payload()
    payload["beratungsprotokoll"] = {"total_active": 0, "latest_entry": None}
    with pytest.raises(DomainError) as exc:
        render_advisory_report_pdf_from_payload(payload, watermark_mode="none")
    assert exc.value.reason_code == "ADVISORY_PROTOCOL_MISSING"
    assert exc.value.http_status == 409
    assert exc.value.as_detail()["message"] == ADVISORY_FINAL_PROTOCOL_MISSING_MESSAGE
    # Codex-Protokollentscheid: ein aktiver Eintrag eines anderen Laufs oder vor
    # dieser Fassung (bound_entries 0) gibt die finale Fassung nicht frei.
    stale = _minimal_payload()
    stale["beratungsprotokoll"]["bound_entries"] = 0
    assert stale["beratungsprotokoll"]["total_active"] == 3
    with pytest.raises(DomainError) as exc_stale:
        render_advisory_report_pdf_from_payload(stale, watermark_mode="none")
    assert exc_stale.value.reason_code == "ADVISORY_PROTOCOL_MISSING"
    # Entwurf und Lesende Ansicht bleiben erlaubt.
    for mode in ("entwurf", "gebuehren"):
        assert render_advisory_report_pdf_from_payload(payload, watermark_mode=mode)[:5] == b"%PDF-"
    # Ein an diesen Lauf gebundener Eintrag gibt das Final frei (Codex-Protokollentscheid).
    ok = _minimal_payload()
    assert ok["beratungsprotokoll"]["bound_entries"] == 3
    assert render_advisory_report_pdf_from_payload(ok, watermark_mode="none")[:5] == b"%PDF-"


@pytest.mark.parametrize("protocol,allowed", [
    ({}, False), (None, False), ({"total_active": 0}, False), ({"total_active": "x"}, False),
    ({"total_active": 1}, True), ({"total_active": 0, "latest_entry": {"id": "l"}}, True),
])
def test_one_protocol_rule_for_plan_gate_and_payload(protocol, allowed):
    from services.advisory_report import advisory_protocol_has_entries
    from services.pdf.documents.advisory_report import _section_has_content

    assert advisory_protocol_has_entries(protocol) is allowed
    assert _section_has_content("beratungsprotokoll", {"beratungsprotokoll": protocol}) is allowed


def test_mandatory_final_sections_literal():
    """A2: Literal statt Modulkonstante -- der Mutant ``{"cost_disclosure"}`` wird rot."""
    from services.pdf.documents.advisory_report import MANDATORY_IN_FINAL, advisory_section_plan

    assert MANDATORY_IN_FINAL == frozenset({"beratungsprotokoll", "cost_disclosure"})
    payload = {"weiteres_vorgehen": {}, "beratungsprotokoll": {}, "cost_disclosure": {"data_pending": True}}
    final = advisory_section_plan(payload, SimpleNamespace(watermark_mode="none"))
    assert {"beratungsprotokoll", "cost_disclosure"} <= {sid for sid, _t in final.sections}


def _portal(monkeypatch, report, draft_notice=None):
    import routers.client_portal as cp

    mandate = SimpleNamespace(id="m-h350", client_id="c-h350")
    monkeypatch.setattr(cp, "get_linked_client_for_user_or_404", lambda user, db: SimpleNamespace(id="c-h350"))
    monkeypatch.setattr(cp, "_assert_portal_report_releasable", lambda *a, **k: draft_notice)
    monkeypatch.setattr(cp, "_assert_portal_output_unchanged", lambda *a, **k: None)
    monkeypatch.setattr(cp, "compute_advisory_report", lambda db, m, client_facing=False: report)
    audits: list = []
    monkeypatch.setattr(cp, "audit_log", lambda db, **k: audits.append(k))
    db = SimpleNamespace(query=lambda *a: SimpleNamespace(filter=lambda *a, **k: SimpleNamespace(first=lambda: mandate)),
                         commit=lambda: None)
    user = SimpleNamespace(id="u-client", full_name="Kunde (fiktiv)", username="kunde")
    return cp, db, user, audits


def test_client_portal_blocks_a_final_report_without_protocol(monkeypatch):
    from fastapi import HTTPException

    from services.recommendation_release_gate import CLIENT_PORTAL_UNAVAILABLE_MESSAGE

    report = {"beratungsprotokoll": {"total_active": 0, "latest_entry": None}}
    cp, db, user, audits = _portal(monkeypatch, report)
    with pytest.raises(HTTPException) as exc:
        cp.client_portal_mandate_report("m-h350", db=db, current_user=user)
    assert exc.value.status_code == 409 and exc.value.detail == CLIENT_PORTAL_UNAVAILABLE_MESSAGE
    assert [a["new_value"] for a in audits] == ["ADVISORY_PROTOCOL_MISSING"]  # Code nur im Audit


def test_client_portal_delivers_with_protocol_or_as_draft(monkeypatch):
    unbound = {"beratungsprotokoll": {"total_active": 1, "latest_entry": {"id": "l"}, "bound_entries": 0}}
    cp, db, user, audits = _portal(monkeypatch, unbound)
    from fastapi import HTTPException

    with pytest.raises(HTTPException):  # aktiver, aber fremder/veralteter Eintrag: gesperrt
        cp.client_portal_mandate_report("m-h350", db=db, current_user=user)
    with_entry = {"beratungsprotokoll": {"total_active": 1, "latest_entry": None, "bound_entries": 1}}
    cp, db, user, audits = _portal(monkeypatch, with_entry)
    assert cp.client_portal_mandate_report("m-h350", db=db, current_user=user)["beratungsprotokoll"]["total_active"] == 1
    assert audits == []
    draft = {"beratungsprotokoll": {"total_active": 0, "latest_entry": None}}
    cp, db, user, audits = _portal(monkeypatch, draft, draft_notice="Entwurf vor Vertragsabschluss")
    out = cp.client_portal_mandate_report("m-h350", db=db, current_user=user)
    assert out["kyc_draft_notice"] == "Entwurf vor Vertragsabschluss" and audits == []


def test_reason_code_is_catalogued():
    from core.reason_codes import ReasonCode

    assert ReasonCode.ADVISORY_PROTOCOL_MISSING.value == "ADVISORY_PROTOCOL_MISSING"


# --- A3: Sprache ------------------------------------------------------------------


def test_customer_titles_are_german_and_shared_with_the_reporting_app():
    """P2-1: Titel aus customer_terms, im PDF-Plan, im Payload-TOC und in der App gleich."""
    from core.customer_terms import (
        ADVISORY_BUILDING_BLOCKS_EMPTY_TEXT, ADVISORY_BUILDING_BLOCKS_TITLE, ADVISORY_STATEMENT_PM_TITLE,
        MAX_DRAWDOWN_LABEL,
    )
    from services.pdf.components.static_texts import KENNZAHLEN_DEFINITIONS
    from services.pdf.documents.advisory_report import _SECTION_TITLES

    assert ADVISORY_BUILDING_BLOCKS_TITLE == "Bausteine der Anlagestrategie"
    assert ADVISORY_STATEMENT_PM_TITLE == "Grundsätze des Portfoliomanagements"
    assert MAX_DRAWDOWN_LABEL == "Maximaler Verlust" == KENNZAHLEN_DEFINITIONS[0][0]  # pk69c
    titles = dict(_SECTION_TITLES)
    assert titles["building_blocks"] == ADVISORY_BUILDING_BLOCKS_TITLE
    assert titles["statement_pm"] == ADVISORY_STATEMENT_PM_TITLE
    sidebar = (REPORTING / "components" / "Sidebar.tsx").read_text(encoding="utf-8")
    blocks = (REPORTING / "pages" / "BuildingBlocks.tsx").read_text(encoding="utf-8")
    statement = (REPORTING / "pages" / "StatementPm.tsx").read_text(encoding="utf-8")
    ausgangslage = (REPORTING / "pages" / "Ausgangslage.tsx").read_text(encoding="utf-8")
    assert f"title: '{ADVISORY_BUILDING_BLOCKS_TITLE}'" in sidebar
    assert f"title: '{ADVISORY_STATEMENT_PM_TITLE}'" in sidebar
    assert f'title="{ADVISORY_BUILDING_BLOCKS_TITLE}"' in blocks and ADVISORY_BUILDING_BLOCKS_EMPTY_TEXT in blocks
    assert f'title="{ADVISORY_STATEMENT_PM_TITLE}"' in statement
    assert f"['{MAX_DRAWDOWN_LABEL}', m.max_drawdown_bps]" in ausgangslage
    for source in (sidebar, blocks, statement, ausgangslage):
        code = "\n".join(line for line in source.splitlines() if not line.strip().startswith(("*", "//", "/*")))
        assert not re.search(r"Building Blocks|Statement aus dem|Statement PM|Goal-Based|Max Drawdown", code)


def test_payload_texts_in_customer_language():
    from services.advisory_report import _build_statement_pm

    principles = {p["key"]: p for p in _build_statement_pm()["principles"]}
    body = principles["verhaltensfehler"]["body"]
    assert "z. B." in body and not re.search(r"Bias|z\.B\.", body)


@pytest.mark.parametrize("text,name", [
    ("Sektion 12 Building Blocks", "building-blocks"),
    ("13 Statement aus dem Portfoliomanagement", "statement-pm"),
    ("Max Drawdown nicht aussagekräftig", "max-drawdown-no-dot"),
    ("(z.B. Home Bias)", "bias"),
    ("Andere Produkte (z.B. Einzeltitel) ohne Zuordnung", "abbrev-no-space"),
    ("Ihr Vermögen (z.B. Kontoguthaben, Wertschriften) im Bericht", "abbrev-no-space"),
    ("Logik (iSAA): Allokation", "isaa"),
    ("Wert (positions[0].ter: COST_FEE_INVALID).", "reason-code-paren"),
])
def test_text_guard_knows_the_new_patterns(text, name):
    from tests.customer_pdf_forbidden_patterns import forbidden_hits

    assert any(hit.startswith(name + ":") for hit in forbidden_hits(text)), forbidden_hits(text)


@pytest.mark.parametrize("text", ["Maximaler Verlust -12.9 %", "z. B. Kontoguthaben", "Bausteine der Anlagestrategie",
                                  "Hedge-Fonds", "Dokument-Nr. a74d0a373eba"])  # pk69c: nur die Dokument-Nr.
def test_text_guard_leaves_customer_language_alone(text):
    from tests.customer_pdf_forbidden_patterns import forbidden_hits

    assert forbidden_hits(text) == []


def test_text_guard_quotes_the_versioned_questionnaire_verbatim():
    """Der Risikofragebogen ist versioniert und gehasht; im Kunden-PDF steht er
    woertlich (auch «z.B.»). Die Ausnahme gilt nur fuer den exakten Fragetext."""
    from services.pdf.components.eignungspruefung import QUESTION_CATALOG
    from tests.customer_pdf_forbidden_patterns import forbidden_hits

    label, question = QUESTION_CATALOG[6]
    assert "z.B." in question  # Fragebogen-Version unveraendert (definition_sha256)
    assert forbidden_hits(f"Frage 6 {label} {question} Antwort CHF 2'000'000 oder mehr") == []
    assert forbidden_hits(f"Frage 6 {label} {question} Weitere Werte (z.B. Konten)")


# --- A3: eine Genauigkeit je Kennzahl ----------------------------------------------


@pytest.mark.parametrize("quota,cap,expected", [
    (264, 300, "Liquiditätsquote der Strategie: 2.6 % (unter der üblichen Obergrenze von 3.0 %). "),
    # pk69i (A1182f P2-B): Grenzwort aus den bps; passt es nicht sichtbar zu den
    # angezeigten Zahlen, steht der exakte Wert dabei (kein «knapp»).
    (299, 300, "Liquiditätsquote der Strategie: 3.0 % (exakt 2.99 %, unter der üblichen Obergrenze von 3.00 %). "),
    (300, 300, "Liquiditätsquote der Strategie: 3.0 % (an der üblichen Obergrenze von 3.0 %). "),
    (301, 300, "Liquiditätsquote der Strategie: 3.0 % (exakt 3.01 %, über der üblichen Obergrenze von 3.00 %). "),
    (306, 300, "Liquiditätsquote der Strategie: 3.1 % (über der üblichen Obergrenze von 3.0 %). "),
    (900, 300, "Liquiditätsquote der Strategie: 9.0 % (über der üblichen Obergrenze von 3.0 %). "),
    (264, None, "Liquiditätsquote der Strategie: 2.6 %. "),
])
def test_liquidity_quota_one_precision_and_boundary_from_unrounded(quota, cap, expected):
    """P2-2: 0.1 % wie die Tabellen; das Grenzwort aus den bps (je 1 bp unter/über)."""
    from services.pdf.components.compliance_audit import _customer_quota_text

    assert _customer_quota_text(quota, cap) == expected


def _lr_tenths(amounts: dict, target: int) -> dict:
    """Unabhaengiges Orakel: grösster Rest auf 0.1 % (Fraction), Gleichstand nach Reihenfolge."""
    total = sum(amounts.values())
    exact = {k: Fraction(v * target, total) for k, v in amounts.items()}
    floor = {k: int(x) for k, x in exact.items()}
    rest = target - sum(floor.values())
    for k in sorted(exact, key=lambda k: -(exact[k] - floor[k]))[:rest]:
        floor[k] += 1
    return floor


def test_wealth_overview_shares_one_decimal_and_add_up():
    from services.pdf.components.vermoegensuebersicht import _make_advisory_table

    rows = [("liquidity", "Liquiditätsreserve", 45_000_000), ("liquidity", "Liquidität", 18_000_000),
            ("bonds", "Obligationen", 54_000_000), ("equities", "Aktien", 139_500_000),
            ("alternatives", "Alternative", 13_500_000)]
    table = _make_advisory_table(
        [{"asset_class": a, "sub_asset_class": s, "current_amount_rappen": v} for a, s, v in rows], "CHF")
    cells = [[re.sub(r"<[^>]+>", "", getattr(c, "text", c)).strip() for c in row] for row in table._cellvalues]  # noqa: SLF001
    shares = {row[0]: row[2] for row in cells[1:]}
    assert all(re.fullmatch(r"\d+\.\d %", v) for v in shares.values()), shares
    buckets = _lr_tenths({"liquidity": 63_000_000, "bonds": 54_000_000, "equities": 139_500_000,
                          "alternatives": 13_500_000}, 1000)
    assert shares["Total Liquidität"] == f"{Decimal(buckets['liquidity']) / 10:.1f} %" == "23.3 %"
    assert shares["Total Aktien"] == "51.7 %" and shares["Total Obligationen"] == "20.0 %"
    tenths = lambda v: int(v.replace(" %", "").replace(".", ""))  # noqa: E731
    assert tenths(shares["Liquiditätsreserve"]) + tenths(shares["Liquidität"]) == tenths(shares["Total Liquidität"])
    assert sum(tenths(v) for k, v in shares.items() if k.startswith("Total ") and k != "Total Beratungsvermögen") == 1000
    assert shares["Total Beratungsvermögen"] == "100.0 %"


def test_dual_precision_guard():
    from tests.customer_pdf_forbidden_patterns import dual_precision_hits

    assert dual_precision_hits(["Liquiditätsquote der Strategie: 2.64 % (übliche Obergrenze 3.00 %).",
                                "Liquidität 2.6 %"]) == ["Liquidität: 2.64 % und 2.6 %"]
    assert dual_precision_hits(["Total Liquidität 630'000 23.33 %", "● Liquidität 23.3 %"]) == \
        ["Liquidität: 23.33 % und 23.3 %"]
    assert dual_precision_hits(["Aktien 51.7 %", "Aktien 74.53 %", "TER 0.24 %", "0.2 %"]) == []
    assert dual_precision_hits(["Liquidität 2.6 %", "Liquidität 2.6 %"]) == []


# --- A4: Stress-Grund ------------------------------------------------------------------


def _structured_note(unavailable=("Dotcom-Crash 2000-2002", "Covid-Crash 2020")):
    from core.customer_terms import stress_note

    return stress_note("CHF", {"equities": "USD", "liquidity": "CHF"}, {}, {}, unavailable_labels=unavailable,
                       fx_sources=[])


def test_stress_omitted_reason_from_the_structured_note():
    from core.customer_terms import STRESS_FX_SINGLE_SOURCE_TEXT, stress_omitted_reason

    reason = stress_omitted_reason(_structured_note())
    assert reason.startswith("Nicht ausgewiesen: Dotcom-Crash 2000-2002 und Covid-Crash 2020. Für diese "
                             "Stresszeiträume fehlen die Wechselkurse nach CHF; ohne Umrechnung zeigt Ares keine Zahlen.")
    assert reason.endswith(STRESS_FX_SINGLE_SOURCE_TEXT + ".")
    assert "Was gezeigt wird" not in reason and "Szenariorenditen" not in reason
    assert stress_omitted_reason(_structured_note(unavailable=())) == ""  # kein belegter Grund -> Rueckfall
    assert stress_omitted_reason("Keine Daten -- bitte Kurse pflegen.") == "Keine Daten."
    assert stress_omitted_reason(None) == ""


def test_section_plan_uses_the_concrete_stress_reason():
    from core.customer_terms import OMITTED_SECTION_REASONS
    from services.pdf.documents.advisory_report import advisory_section_plan

    payload = {"stress_replay": {"data_pending": True, "scenarios": [], "note": _structured_note()}}
    omitted = {sid: r for sid, _t, r in advisory_section_plan(payload, SimpleNamespace(watermark_mode="entwurf")).omitted}
    assert omitted["stress_replay"].startswith("Nicht ausgewiesen: Dotcom-Crash 2000-2002")
    payload["stress_replay"]["note"] = None
    omitted = {sid: r for sid, _t, r in advisory_section_plan(payload, SimpleNamespace(watermark_mode="entwurf")).omitted}
    assert omitted["stress_replay"] == OMITTED_SECTION_REASONS["stress_replay"]


# --- A5: Abstaende ------------------------------------------------------------------


def test_flowing_sections_keep_a_gap_and_the_suitability_box_has_no_blank_row():
    from reportlab.platypus import CondPageBreak, Spacer

    from services.pdf.documents.advisory_report import (
        _SECTION_GAP, TocSectionAnchor, _build_all_flowables, _ss_empty_state, make_advisory_styles,
    )
    from services.pdf.fonts import GapUnlessTop

    styles = make_advisory_styles()
    flow = _build_all_flowables(_minimal_payload(), styles, document_state=SimpleNamespace(
        watermark_mode="entwurf", view_reason=None))
    anchors = [i for i, f in enumerate(flow) if isinstance(f, TocSectionAnchor)
               and f.section_id in ("cost_disclosure", "compliance_audit", "beratungsprotokoll")]
    assert len(anchors) >= 2
    for i in anchors:
        assert isinstance(flow[i - 1], CondPageBreak) and isinstance(flow[i - 2], GapUnlessTop), flow[i - 2:i]
        assert flow[i - 2]._gap >= 6 * 72 / 25.4  # noqa: SLF001
    assert _SECTION_GAP >= 6 * 72 / 25.4
    box = _ss_empty_state(styles, status="ok", status_text="Für die dokumentierten Beratungen liegt sie vor.")
    assert len(box._cellvalues) == 2  # noqa: SLF001 - Titel und Text, keine Abstandszeile
    assert not any(isinstance(cell, Spacer) for row in box._cellvalues for cell in row)  # noqa: SLF001


def test_gap_disappears_at_the_top_of_a_page():
    from services.pdf.fonts import GapUnlessTop

    gap = GapUnlessTop(20)
    gap.canv = SimpleNamespace(_doctemplate=SimpleNamespace(frame=SimpleNamespace(_atTop=True)))
    assert gap.wrap(100, 500) == (100, 0.0)
    gap.canv = SimpleNamespace(_doctemplate=SimpleNamespace(frame=SimpleNamespace(_atTop=False)))
    assert gap.wrap(100, 500) == (100, 20.0)
    assert gap.wrap(100, 5) == (100, 5.0)


# --- P3-1: Wortbreite --------------------------------------------------------------


def test_fit_word_font_size_keeps_the_two_percent_reserve():
    """M-G: 0.98 -> 1.0 wird rot (die Schrift laesst 2 % der Breite frei)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    from services.pdf.fonts import FIT_WORD_RESERVE
    from services.pdf.styles import FONT_BOLD, fit_word_font_size

    assert FIT_WORD_RESERVE == 0.98
    label, width = "Kapitalerhaltungsorientiert", 150.0
    size = fit_word_font_size(label, FONT_BOLD, 16, width)
    used = stringWidth(label, FONT_BOLD, size)
    assert used <= 0.98 * width + 1e-6
    assert used >= 0.97 * width  # eng: so gross wie moeglich innerhalb der Reserve


def test_label_is_hyphenated_at_a_syllable_never_broken_silently():
    """P3-1: reicht ``min_size`` nicht, Trennung an einer Silbengrenze mit Strich."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.platypus import Paragraph
    from reportlab.lib.styles import ParagraphStyle

    from services.pdf.styles import FONT_BOLD, fit_word_label

    text, size = fit_word_label("Kapitalerhaltungsorientiert", FONT_BOLD, 16, 60, min_size=9)
    assert size == 9
    lines = text.split("\n")
    assert lines == ["Kapital-", "erhaltungs-", "orientiert"]
    assert "".join(line.rstrip("-") for line in lines) == "Kapitalerhaltungsorientiert"
    assert all(stringWidth(line, FONT_BOLD, size) <= 0.98 * 60 for line in lines)
    # ReportLab setzt genau diese Zeilen (kein weiterer, stummer Bruch).
    para = Paragraph(text.replace("\n", "<br/>"), ParagraphStyle("t", fontName=FONT_BOLD, fontSize=size, leading=size * 1.2))
    para.wrap(60, 1000)
    assert [" ".join(w.text for w in line.words).strip() if hasattr(line, "words") else "".join(
        str(x) for x in line[1]).strip() for line in para.blPara.lines] == lines
    # Passt es: unveraendert; Kurzetikett hat Vorrang vor der Trennung.
    assert fit_word_label("Ausgewogen", FONT_BOLD, 16, 300) == ("Ausgewogen", 16.0)
    assert fit_word_label("Kapitalerhaltungsorientiert", FONT_BOLD, 16, 80, short_label="Kapitalerhalt")[0] == "Kapitalerhalt"
    # Passt auch das Kurzetikett nicht, wird getrennt (nie ein zu breites Kurzetikett).
    assert fit_word_label("Kapitalerhaltungsorientiert", FONT_BOLD, 16, 50, short_label="Kapitalerhalt")[0].count("-\n") >= 1


# --- P3-2: Kundenfassung von Hinweisen ------------------------------------------------


@pytest.mark.parametrize("raw,expected", [
    ("Kurs fehlt — bitte Kurs erfassen. Zweiter Satz.", "Kurs fehlt. Zweiter Satz."),  # M-F
    ("Kurs fehlt -- bitte Kurs erfassen. Zweiter Satz.", "Kurs fehlt. Zweiter Satz."),
    # G5-Sichtung Depot-Check: Anweisung mit Begruendung nach dem Komma.
    ("Einstufung unklar für 59.0 % des Depots (Hinweisschwelle 30 %) -- Produkt-/Positions-Metadaten "
     "pflegen, verdeckte Illiquidität kann andernfalls unerkannt bleiben.",
     "Einstufung unklar für 59.0 % des Depots (Hinweisschwelle 30 %)."),
    ("Befund -- Werte, die fehlen, bleiben offen.", "Befund -- Werte, die fehlen, bleiben offen."),
    ("Kurs fehlt (Tageskurse in der Administration pflegen) und weiter.", "Kurs fehlt und weiter."),
    ("Die Strategie ist veraltet. Risikoprofil prüfen und Strategie neu berechnen.", "Die Strategie ist veraltet."),
    ("Die Strategie ist veraltet. Bitte Strategie neu berechnen.", "Die Strategie ist veraltet."),
    ("Hinweis: Soll-Allokation veraltet. Strategie neu berechnen.", "Hinweis: Soll-Allokation veraltet."),
    ("Kosten unbestimmt -- Strategie neu berechnen.", "Kosten unbestimmt."),
    ("Summen gesperrt: Bewertung fehlt (positions: VALUATION_MISSING).", "Summen gesperrt: Bewertung fehlt."),
    ("Die Liquidität (z. B. Konto) ist hoch. Ende.", "Die Liquidität (z. B. Konto) ist hoch. Ende."),
    ("Keine vollständigen Jahresrenditen gepflegt — bitte Admin > Annual-Returns ausfüllen.",
     "Für den gewählten Zeitraum fehlen vollständige Jahresrenditen."),
    ("Keine vollständigen Jahresrenditen vorhanden.", "Für den gewählten Zeitraum fehlen vollständige Jahresrenditen."),
    ("Strategie neu berechnen.", ""),
])
def test_customer_notice_text_removes_instructions_sentence_by_sentence(raw, expected):
    from core.customer_terms import customer_notice_text

    out = customer_notice_text(raw)
    assert out == expected
    assert not re.search(r"\b(?:und|oder|Bitte)\.$", out)


def test_cost_pending_text_reaches_the_customer_without_code():
    """P3-5: der Pending-Text des Gebührenmodells (cost_disclosure) ohne Code/Anweisung."""
    from reportlab.platypus import SimpleDocTemplate
    from pypdf import PdfReader

    from services.pdf.components.kostenausweis import build_kostenausweis_flowables
    from services.pdf.documents.advisory_report import make_advisory_styles

    raw = ("Das Gebührenmodell der Empfehlung enthält einen unverwertbaren Wert (positions[0].ter_bps: "
           "COST_FEE_VALUE_INVALID). Der Kostenausweis wird nicht mit einer angenommenen Null berechnet -- "
           "Gebühren im Gebührenmodell korrigieren und Strategie neu berechnen.")
    buf = BytesIO()
    SimpleDocTemplate(buf).build(build_kostenausweis_flowables(
        {"data_pending": True, "warnings": [raw]}, make_advisory_styles(), kicker="Sektion 1"))
    text = " ".join(PdfReader(BytesIO(buf.getvalue())).pages[0].extract_text().split())
    assert "enthält einen unverwertbaren Wert. Der Kostenausweis wird nicht mit einer angenommenen Null berechnet." in text
    assert "COST_" not in text and "neu berechnen" not in text and "positions[0]" not in text


# --- P3-3: Fuellmessung --------------------------------------------------------------


def _page(draw) -> object:
    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen.canvas import Canvas

    buf = BytesIO()
    canvas = Canvas(buf, pagesize=A4)
    draw(canvas, *A4)
    canvas.showPage()
    canvas.save()
    return PdfReader(BytesIO(buf.getvalue())).pages[0]


def test_fill_ignores_a_light_box_but_counts_text_charts_and_dark_areas():
    from tests.test_pk69_customer_pdf_layout import _fill

    def light_box(c, w, h):
        c.setFillColorRGB(0.95, 0.94, 0.92)
        c.rect(40, h * 0.12, w - 80, h * 0.76, stroke=0, fill=1)
        c.setFillColorRGB(0, 0, 0)
        c.drawString(60, h * 0.8, "Eine Zeile in einer hellen Box.")

    def dark_box(c, w, h):
        c.setFillColorRGB(0.06, 0.09, 0.16)
        c.rect(40, h * 0.12, w - 80, h * 0.76, stroke=0, fill=1)

    def chart(c, w, h):
        c.setStrokeColorRGB(0.1, 0.3, 0.6)
        path = c.beginPath()
        path.moveTo(60, h * 0.15)
        for i in range(1, 20):
            path.lineTo(60 + i * 25, h * 0.15 + (i % 5) * h * 0.14)
        c.drawPath(path, stroke=1, fill=0)

    assert _fill(_page(light_box)) < 0.05
    assert _fill(_page(dark_box)) > 0.9
    assert _fill(_page(chart)) > 0.5


def _pages_of(flowables) -> int:
    from pypdf import PdfReader
    from reportlab.platypus import SimpleDocTemplate

    buf = BytesIO()
    SimpleDocTemplate(buf).build(flowables)
    return len(PdfReader(BytesIO(buf.getvalue())).pages)


@pytest.mark.parametrize("used_share,pages", [(0.05, 1), (0.2, 1), (0.3, 2), (0.7, 2)])
def test_section_page_break_flows_only_after_a_sparse_rest(used_share, pages):
    """A5 (P2-5): nach dem Rest einer langen Tabelle (unter 25 % belegt) beginnt
    der naechste Abschnitt auf derselben Seite, sonst wie bisher oben."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet

    from services.pdf.fonts import SPARSE_PAGE_USED, SectionPageBreak

    assert SPARSE_PAGE_USED == 0.25
    frame_h = A4[1] - 2 * 72 - 12  # SimpleDocTemplate: 1 Zoll Rand, 6 pt Rahmenpolster
    body = getSampleStyleSheet()["BodyText"]
    flow = [Spacer(1, used_share * frame_h), SectionPageBreak(8 * mm, 60 * mm), Paragraph("Sektion 5", body)]
    assert _pages_of(flow) == pages


@pytest.mark.parametrize("raw,expected", [
    ("2026-12-28", "28.12.2026"), ("2026-12-28T10:00:00Z", "28.12.2026"), ("2026-12-28 10:00", "28.12.2026"),
    ("28.12.2026", "28.12.2026"), ("", ""), (None, ""), ("2026-12", "2026-12"), ("2026-12-28x", "2026-12-28x"),
])
def test_swiss_date_text(raw, expected):
    """P3-4: Bewertungsstand im Schweizer Format wie die übrigen Daten."""
    from core.customer_terms import swiss_date_text, valuation_as_of_text

    assert swiss_date_text(raw) == expected
    if expected:
        assert valuation_as_of_text(raw) == expected  # pk69c: ohne Hash der Kursbasis
