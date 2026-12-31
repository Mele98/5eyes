"""[INT] 4a: DepotCheckAnalysisV3 = Vereinigung aller integrierten Pakete.

V3 wird in tester/2026-12-26a von #1165 (Gebuehren je Vergleichsseite) und
#1166 (Tracking Error / Bonitaet, CMA-Bindung) eingefuehrt ([INT] 2 der Runde
3e). #1167 (H-318b) legt neue Ergebnisfelder in denselben Snapshot, ohne die
Version zu erhoehen (PR-Beschreibung «Neue Felder fuer DepotCheckAnalysisV3»):

* ``result.depot_basis`` und ``buckets[*].depot_basis`` (Ziel/Band auf dem Depotwert),
* ``result.ist_anzeige`` (IST-Tabelle mit Summe 100.0 %) und ``result.band_hinweise``,
* ``display_amounts.hinweis`` (abgeleitet aus dem gebundenen Kostenausweis).

Gespeicherte Analysen ohne diese Felder (V1/V2 und V3 vor #1167) zeigen in API/App
und PDF dasselbe: abgeleitet NUR aus dem gespeicherten Ergebnis (eine Funktion,
``stored_display_fields``), nie live nachgerechnet. Gespeicherte Analysen rendern
bitgleich, auch wenn die Live-Rechnung der Depotbasis sich aendert.
"""
from __future__ import annotations

import copy
from datetime import date, datetime

import pytest

from services import depot_check_snapshot as dca
from services.depot_snapshot import _sha256
# zb32: _mixed_case/_seed erfassen den Bestand am festen Stichtag von test_h306 (TODAY);
# dieselbe Wanduhr binden, sonst laeuft der Test an der Wanduhr gegen einen alten Bestand.
from tests.test_h306_dc_rechnung import _fixed_import_clock, _request, _snapshot_and_analysis, session_factory  # noqa: F401,E501
from tests.test_h318b_depotcheck import _mixed_case

_V3_RESULT_FIELDS = ("depot_basis", "ist_anzeige", "band_hinweise", "tracking_error_exante", "bond_credit_quality")


class _FrozenClock(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: ARG003
        return cls(2026, 12, 27, 9, 30)


@pytest.fixture(autouse=True)
def _frozen_footer_clock(monkeypatch):
    import services.pdf.components.footer as footer

    monkeypatch.setattr(footer, "datetime", _FrozenClock)


def _as_pre_1167(analysis: dict) -> dict:
    """V3 wie in tester/2026-12-26a gespeichert (vor #1167): ohne die neuen Felder."""
    legacy = copy.deepcopy(analysis)
    for key in ("depot_basis", "ist_anzeige", "band_hinweise"):
        legacy["result"].pop(key)
    for info in legacy["result"]["buckets"].values():
        info.pop("depot_basis", None)
    legacy["result_hash"] = _sha256(legacy["result"])
    legacy["analysis_hash"] = _sha256({key: legacy[key] for key in dca._BODY_KEYS})
    legacy["analysis_snapshot_id"] = f"dca-{legacy['analysis_hash'][:24]}"
    return dca.verify_depot_check_analysis(legacy)


def _render(data) -> bytes:
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="Muster Mandat", advisor_name="Anna Beratung", advisor_org="Beratungshaus",
                     report_date=date(2026, 12, 27), audit_hash="dca-int4a")
    return ReportLabRenderer().render_depotcheck(ctx, data)


@pytest.fixture
def stored(session_factory):  # noqa: F811
    from routers.pdf_reports import _build_depotcheck_data

    with session_factory() as s:
        m, adv = _mixed_case(s)
        _snap, created = _snapshot_and_analysis(s, m, adv)
        analysis = dca.load_depot_check_analysis(s, m, created["analysis_snapshot_id"])
        yield {"s": s, "m": m, "analysis": analysis, "build": lambda a: _build_depotcheck_data(m, s, analysis=a)}


def test_v3_result_carries_the_fields_of_every_integrated_package(stored):
    analysis = stored["analysis"]
    assert analysis["analysis_version"] == dca.DEPOT_CHECK_ANALYSIS_VERSION == "DepotCheckAnalysisV3"
    result = analysis["result"]
    for key in _V3_RESULT_FIELDS:
        assert key in result, key
    assert result["depot_basis"]["status"] == "angewendet"
    assert all("depot_basis" in info for info in result["buckets"].values())
    assert sum(row["soll_bps"] for row in (i["depot_basis"] for i in result["buckets"].values())) == 10000
    for key in ("side_fees", "side_fees_hash", "cma_hash", "correlation_matrix_digest"):
        assert key in analysis["inputs"], key
    # Die gespeicherte Analyse liefert die Felder unveraendert aus (API = gespeichert).
    payload = dca.public_depot_check_payload(analysis)
    for key in ("depot_basis", "ist_anzeige", "band_hinweise"):
        assert payload[key] == result[key], key
    assert dca.stored_display_fields(result) == {key: result[key] for key in dca.V3_DISPLAY_FIELDS}


def test_pre_1167_v3_shows_the_same_derived_fields_in_api_and_pdf(stored):
    """Eine V3 ohne die #1167-Felder: API/App und PDF leiten Anzeige und
    Punktband-Hinweise aus dem GESPEICHERTEN Ergebnis ab (eine Funktion); keine
    Depotbasis (Strategiequoten gelten), nie nachgerechnet."""
    from services.depot_check import fixed_reserve_notes, ist_bucket_display

    legacy = _as_pre_1167(stored["analysis"])
    result = legacy["result"]
    payload = dca.public_depot_check_payload(legacy)
    assert payload["depot_basis"] is None
    expected_ist = ist_bucket_display(result["buckets"], result["total_advisory_wealth_rappen"])
    assert expected_ist is not None and payload["ist_anzeige"] == expected_ist
    expected_notes = fixed_reserve_notes(result["buckets"], legacy["currency"])
    assert payload["band_hinweise"] == expected_notes
    pdf = stored["build"](legacy)
    assert pdf.depot_basis_note is None
    assert pdf.ist_display == payload["ist_anzeige"]
    assert pdf.band_notes == payload["band_hinweise"]  # PDF = App (ohne Depotbasis kein Kurzhinweis)
    # Das gespeicherte Ergebnis selbst bleibt unveraendert (Hash gilt weiter).
    assert legacy["result_hash"] == _sha256(legacy["result"]) and "depot_basis" not in legacy["result"]


def test_stored_v3_renders_bit_identically_without_recomputing(stored, monkeypatch):
    """Gespeicherte V3 (mit und ohne #1167-Felder): ein spaeteres Rendern ist
    bitgleich, auch wenn die Live-Rechnung der Depotbasis sich aendert."""
    import services.depot_check as depot_check

    analysis = stored["analysis"]
    legacy = _as_pre_1167(analysis)
    first = _render(stored["build"](analysis))
    first_legacy = _render(stored["build"](legacy))
    assert first != first_legacy  # die Depotbasis ist sichtbar (Kontrolle)

    real = depot_check.depot_check_basis

    def _changed(*args, **kwargs):
        out = real(*args, **kwargs)
        if out:
            out = {**out, "hinweis": "LIVE GEAENDERT", "erlaeuterung": "LIVE GEAENDERT"}
        return out

    monkeypatch.setattr(depot_check, "depot_check_basis", _changed)
    assert _render(stored["build"](analysis)) == first
    assert _render(stored["build"](legacy)) == first_legacy


def test_tracking_error_and_credit_quality_blocks_are_never_torn_apart(session_factory, monkeypatch):  # noqa: F811
    """[INT] 4a (G5): #1167 zieht die Waehrungen auf die Seite «Ihr heutiges
    Depot», #1166 haengt Tracking Error und Bonitaet dahinter. Im Fall
    Foundation stand der Titel «Bonität der Obligationen» samt Satz unten auf
    S. 3, die Tabelle ohne Titel auf S. 4. Jeder Block (Titel, Saetze, Tabelle,
    Hinweise) bleibt auf einer Seite."""
    import re
    from io import BytesIO

    from pypdf import PdfReader

    from routers.pdf_reports import get_depotcheck_pdf
    from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _seed

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A[:3])
        _snap, created = _snapshot_and_analysis(s, m, adv)
        resp = get_depotcheck_pdf(m.id, _request(), analysis_snapshot_id=created["analysis_snapshot_id"], db=s,
                                  current_user=adv)
    pages = [re.sub(r"\s+", " ", p.extract_text() or "") for p in PdfReader(BytesIO(resp.body)).pages]
    # int4b (#1166 C-H333-07): Gruppen ohne Betrag entfallen -- im Fall Foundation
    # (nur Obligationen ohne erfasstes Rating) gibt es keine Zeile «Investment
    # Grade»; geprueft werden Tabellenkopf, die gezeigte Zeile und der Fondshinweis.
    blocks = {"BONITÄT DER OBLIGATIONEN": ("Bonität Heute Strategie", "Kein Rating erfasst 100.0 % 100.0 %",
                                           "Bei Fonds ist ein einziges"),
              "ABWEICHUNG VON DER STRATEGIE": ("Grösster Beitrag:", "Modellwert;")}
    for title, parts in blocks.items():
        hits = [i for i, page in enumerate(pages) if title in page.upper()]
        assert hits, title
        page = pages[hits[0]]
        for part in parts:
            assert part in page, (title, part, hits[0] + 1)
