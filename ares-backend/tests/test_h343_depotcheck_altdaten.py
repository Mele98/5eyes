"""Codex H-343 (28.12.) C-H343-01: Abdeckung aus gerundeten Altdaten.

Liegen nur gerundete bps vor (gespeicherte Ergebnisse ohne
``exposure_zuordnung``), belegt die Quote c nur das Intervall
[c - 0.5, c + 0.5] bp. Daraus wird nie eine tatsaechliche Quote behauptet:
* Obergrenze unter 80 % (c <= 7'999 bp): «unter 80 % (aus gerundeten
  Altdaten, ohne genaue Quote)»;
* Schwelle im Intervall (c = 8'000 bp): Sperre bleibt, Text «Abdeckung aus
  gerundeten Altdaten nicht sicher bestimmbar»;
* Untergrenze ab 80 % (c >= 8'001 bp): Aussage erlaubt.
Mit exakten Betraegen (neu) gilt C-H333-09 unveraendert: 79'990 und 79'999 von
100'000 gesperrt mit abgerundeter Quote, 80'000 und 80'001 frei.

Kanaele: API (Hinweise des Ergebnisses), App (``dcRenderWarnings``), PDF
Depotcheck, Beratungsbericht (Branchenanalyse). Orakel: Fraction.
"""
from __future__ import annotations

import sys
from fractions import Fraction
from io import BytesIO
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests import test_portfolio_generate_after_saa_recalc as _po_recalc  # noqa: E402
from tests.test_h306_dc_rechnung import (  # noqa: E402,F401
    _ext,
    _fixed_import_clock,
    _foundation,
    _live,
    _put_external,
)

LEGACY_BELOW = ("Länder: keine Aussage zu Über- oder Untergewichten – zugeordnet sind unter 80 % "
                "(aus gerundeten Altdaten, ohne genaue Quote).")
LEGACY_UNSURE = ("Länder: keine Aussage zu Über- oder Untergewichten – Abdeckung aus gerundeten Altdaten "
                 "nicht sicher bestimmbar (Schwelle 80 %).")
BPS = (7999, 8000, 8001)


def _floor_tenths(part: int, total: int) -> str:
    tenths = int(Fraction(part * 1000, total))
    return f"{tenths // 10}.{tenths % 10}"


def _legacy_expected(c: int) -> str | None:
    """Orakel: Intervall [c - 1/2, c + 1/2] bp gegen 8000 bp."""
    lo, hi = Fraction(2 * c - 1, 2), Fraction(2 * c + 1, 2)
    if lo >= 8000:
        return None
    return LEGACY_BELOW if hi < 8000 else LEGACY_UNSURE


def _new_expected(assigned: int, total: int = 100000) -> str | None:
    if Fraction(assigned, total) >= Fraction(4, 5):
        return None
    return ("Länder: keine Aussage zu Über- oder Untergewichten – zugeordnet sind unter 80 % "
            f"({_floor_tenths(assigned, total)} %, abgerundet).")


def _api_warnings(c_or_assigned: int, *, legacy: bool) -> list[str]:
    """Das Ergebnis, wie ``compute_depot_check`` (neu) bzw. ein gespeichertes
    Ergebnis ohne Betraege (alt) es traegt, durch die Original-Hinweisfunktion."""
    from types import SimpleNamespace

    from services.depot_check import _aggregate_warnings, _init_result_dict
    from services.product_exposures import (
        UNASSIGNED_EXPOSURE_KEY,
        aggregate_exposures,
        exposure_assignment,
        exposure_coverage_bps,
    )

    result = _init_result_dict(SimpleNamespace(id="m", base_currency="CHF"))
    if legacy:
        c = c_or_assigned
        agg = {"CH": c, UNASSIGNED_EXPOSURE_KEY: 10000 - c}
        zuordnung = None
    else:
        weights = {"a": c_or_assigned, "b": 100000 - c_or_assigned}
        agg = aggregate_exposures(weights, {"a": {"CH": 10000}})
        zuordnung = {"country": exposure_assignment(weights, {"a": {"CH": 10000}})}
    result.update(ist_bewertung_status="vollstaendig", country_exposure_bps=agg,
                  country_exposure_coverage_bps=exposure_coverage_bps(agg),
                  country_exposure_drift_bps={"CH": agg["CH"] - 3000},
                  soll_country_exposure_bps={"CH": 3000, "DE": 7000})
    if zuordnung:
        result["exposure_zuordnung"] = zuordnung
    else:
        result.pop("exposure_zuordnung", None)
    _aggregate_warnings(result)
    return result["warnings"]


def _coverage_line(warnings: list[str]) -> str | None:
    lines = [w for w in warnings if w.startswith("Länder: keine Aussage")]
    assert len(lines) <= 1, warnings
    return lines[0] if lines else None


def _app_html(warnings: list[str]) -> str:
    import json
    import shutil
    import subprocess

    from tests.monolith_source import read_monolith_bundle
    from tests.test_h306_dc_presentation import _js_function

    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    script = ("var els={};var document={getElementById:function(id){return els[id]||(els[id]={innerHTML:''});}};"
              "function escapeHtml(s){return String(s);}\n" + _js_function(read_monolith_bundle(), "dcRenderWarnings")
              + f"\ndcRenderWarnings({json.dumps(warnings)});process.stdout.write(els['dc-warnings'].innerHTML);")
    res = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert res.returncode == 0, res.stderr
    return res.stdout


def _pdf_text(warnings: list[str]) -> str:
    from dataclasses import replace

    from pypdf import PdfReader

    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.pdf.test_depotcheck_soll_analysis import _context, _data

    pdf = ReportLabRenderer().render_depotcheck(_context(), replace(_data(), warnings=list(warnings)))
    return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages).split())


def _report_analyse(c_or_assigned: int, *, legacy: bool) -> str:
    """Beratungsbericht, Branchenanalyse: neu mit Betraegen, alt nur aus den
    gerundeten bps der Positionen (``nicht zugeordnet``)."""
    from services.advisory_report import _default_analyse_branchen
    from services.product_exposures import UNASSIGNED_EXPOSURE_KEY

    if legacy:
        c, assignment = c_or_assigned, None
    else:
        c = int(Fraction(c_or_assigned * 10000, 100000))
        assignment = {"zugeordnet": c_or_assigned, "gesamt": 100000}
    items = [{"label": "Technologie", "ist_bps": c, "drift_bps": 2000},
             {"label": UNASSIGNED_EXPOSURE_KEY, "ist_bps": 10000 - c, "drift_bps": 0}]
    return _default_analyse_branchen(items, assignment)


CASES = [("alt", c) for c in BPS] + [("neu", a) for a in (79990, 80000, 80010)]


def _expected(kind: str, value: int) -> str | None:
    return _legacy_expected(value) if kind == "alt" else _new_expected(value)


# ------------------------------------------------------------------ Kanaele
def test_api_channel_new_and_legacy_at_7999_8000_8001_bp():
    """API (Hinweise des Ergebnisses): alt 7'999/8'000/8'001 bp ohne Betraege,
    neu 79'990/80'000/80'010 von 100'000 (= 7'999/8'000/8'001 bp)."""
    got = []
    for kind, value in CASES:
        warnings = _api_warnings(value, legacy=kind == "alt")
        want = _expected(kind, value)
        assert _coverage_line(warnings) == want, (kind, value, warnings)
        assert any("Überhang" in w for w in warnings) is (want is None), (kind, value, warnings)
        got.append(want)
    assert got == [LEGACY_BELOW, LEGACY_UNSURE, None, _new_expected(79990), None, None]
    for text in (LEGACY_BELOW, LEGACY_UNSURE):
        for wrong in ("79.9 %", "80.0 %", "abgerundet", "mindestens"):
            assert wrong not in text
    # die bisherigen exakten Faelle (C-H333-09) behalten ihr Verhalten
    for assigned in (79990, 79999, 80000, 80001):
        line = _coverage_line(_api_warnings(assigned, legacy=False))
        assert line == _new_expected(assigned)
        assert (line is not None and "(79.9 %, abgerundet)" in line) is (assigned < 80000)


def test_app_channel_new_and_legacy():
    for kind, value in CASES:
        want = _expected(kind, value)
        if want is not None:
            assert want in _app_html(_api_warnings(value, legacy=kind == "alt")), (kind, value)
    assert LEGACY_UNSURE in _app_html(_api_warnings(8000, legacy=True))


def test_pdf_depotcheck_channel_new_and_legacy():
    for kind, value in CASES:
        want = _expected(kind, value)
        text = _pdf_text(_api_warnings(value, legacy=kind == "alt"))
        if want is None:
            assert "Länder: keine Aussage" not in text, (kind, value)
        else:
            assert want in text, (kind, value)
    assert "79.9 %, abgerundet" not in _pdf_text(_api_warnings(8000, legacy=True))


def test_advisory_report_channel_new_and_legacy():
    for kind, value in CASES:
        want = _expected(kind, value)
        report = _report_analyse(value, legacy=kind == "alt")
        if want is None:
            assert "keine Aussage" not in report, (kind, value, report)
        else:
            assert report == want.replace("Länder:", "Sektoren der Aktien:"), (kind, value, report)


# --------------------------------------------------------------------------- alt
def test_legacy_exactly_at_the_threshold_stays_blocked_and_says_undetermined():
    """Codex-Probe probe343.py 1167: 80'000/100'000 ohne Betragsfelder."""
    from services.product_exposures import (
        assignment_from_coverage_bps,
        coverage_block_note,
        coverage_reaches_statement_minimum,
    )

    assignment = assignment_from_coverage_bps(8000)
    assert not coverage_reaches_statement_minimum(assignment)
    note = coverage_block_note("Länder", assignment)
    assert note == LEGACY_UNSURE
    assert "zugeordnet sind unter 80" not in note


def test_legacy_boundary_against_the_interval_oracle():
    from services.product_exposures import (
        assignment_from_coverage_bps,
        coverage_block_note,
        coverage_reaches_statement_minimum,
    )

    for c in (0, 1, 7000, 7998, 7999, 8000, 8001, 8002, 10000):
        assignment = assignment_from_coverage_bps(c)
        want = _legacy_expected(c)
        assert coverage_reaches_statement_minimum(assignment) is (want is None), c
        if want is not None:
            assert coverage_block_note("Länder", assignment) == want, c


# ------------------------------------------------------------- end-to-end
def test_live_depot_check_new_amounts_and_the_same_result_read_as_legacy(tmp_path):
    """End-to-end (API): Konto (Sektor Cash) und Fremdaktie ohne Sektordaten
    bei 7'999 / 8'000 / 8'001 bp. Neu mit Betraegen wie bisher; dasselbe
    Ergebnis ohne Betraege gelesen (gespeicherter Altstand) behauptet keine Quote."""
    from services.depot_check import _aggregate_warnings

    seen = []
    for i, (liquid, equity) in enumerate(((79990, 20010), (80000, 20000), (80010, 19990))):
        (tmp_path / str(i)).mkdir()
        gen = _po_recalc.session_factory.__wrapped__(tmp_path / str(i))  # je Depot eine eigene DB
        try:
            with next(gen)() as s:
                m, adv = _foundation(s)
                _put_external(s, m, adv, [
                    _ext("Konto", "Liquidität", "CHF", 0) | {"market_value_rappen": liquid},
                    _ext("Fremdaktie ohne Daten", "Aktien", "CHF", 0) | {"market_value_rappen": equity},
                ])
                live = _live(s, m, adv)
        finally:
            gen.close()
        c = live["sector_exposure_coverage_bps"]
        assert c == int(Fraction(liquid * 10000, liquid + equity))
        too_low = [w for w in live["warnings"] if w.startswith("Sektoren: keine Aussage")]
        new_want = _new_expected(liquid, liquid + equity)
        assert too_low == ([new_want.replace("Länder:", "Sektoren:")] if new_want else []), live["warnings"]
        legacy = {**live, "warnings": [], "exposure_zuordnung": {}}
        _aggregate_warnings(legacy)
        old = [w for w in legacy["warnings"] if w.startswith("Sektoren: keine Aussage")]
        legacy_want = _legacy_expected(c)
        assert old == ([legacy_want.replace("Länder:", "Sektoren:")] if legacy_want else []), legacy["warnings"]
        seen.append((c, bool(too_low), bool(old)))
    assert seen == [(7999, True, True), (8000, False, True), (8001, False, False)]
