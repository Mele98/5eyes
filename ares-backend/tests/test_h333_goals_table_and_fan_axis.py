"""Codex H-333 (27.12.) C-H333-05: Zieltabelle und Faecherachse (Beratungsbericht).

P1: Bei knappem Seitenrest stand die letzte Zielzeile (32 %) allein und ohne
Kopf auf der Folgeseite (repeatRows=0). Jetzt: Kopf wiederholt und je Teil
mindestens zwei Zielzeilen, sonst beginnt die ganze Tabelle auf der neuen Seite
(``HeadKeepingTable``, Wortlaut wie #1173 -- faellt bei der Integration zusammen).
P2: 45 Perioden ab 2026 enden am 31.12.2070; die Achse zeigte als letzte Marke
2071 (Jahresanfang danach). Jetzt Jahresenden und «heute» fuer den Anfangsbestand;
die Daten bleiben unveraendert.
"""
from __future__ import annotations

import sys
from io import BytesIO
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.test_h318c_prognose_fixes import _four_goals  # noqa: E402

HEAD = "Erfolgs"  # Kopfzelle der Zieltabelle («Erfolgs-Wkt.»)


def _render_goals_with_remaining(slack_pt: float) -> list[str]:
    """Zieltabelle so, dass auf Seite 1 nur ``Tabellenhoehe - slack_pt`` frei ist."""
    from pypdf import PdfReader
    from reportlab.platypus import SimpleDocTemplate, Spacer

    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _goals_table
    from services.pdf.fonts import register_editorial_fonts

    register_editorial_fonts()
    styles = make_advisory_styles()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf)
    probe = _goals_table(_four_goals(), styles)
    _w, h = probe.wrap(doc.width, doc.height)
    doc.build([Spacer(1, doc.height - 12 - h + slack_pt), _goals_table(_four_goals(), styles)])
    return [p.extract_text() or "" for p in PdfReader(BytesIO(buf.getvalue())).pages]


_GOAL_LABELS = ("Eigenmittel Ferienhaus 2028", "Familienvermögen 2035", "Einkommensbrücke Pension",
                "Mindestrendite Beratungsvermögen")


@pytest.mark.parametrize("slack_pt", [10, 40, 80, 120, 160])
def test_goal_rows_never_stand_alone_or_without_head(slack_pt):
    pages = _render_goals_with_remaining(slack_pt)
    rows_per_page = [sum(label in " ".join(page.split()) for label in _GOAL_LABELS) for page in pages]
    assert sum(rows_per_page) == len(_GOAL_LABELS), rows_per_page
    for page, rows in zip(pages, rows_per_page):
        if rows:
            assert HEAD in page, (slack_pt, rows_per_page)  # Kopf auf jeder Seite mit Zielzeilen
            assert rows >= 2, (slack_pt, rows_per_page)  # nie eine Zielzeile allein


def test_goals_table_repeats_its_head():
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _goals_table
    from services.pdf.fonts import HeadKeepingTable

    table = _goals_table(_four_goals(), make_advisory_styles())
    assert isinstance(table, HeadKeepingTable) and table.repeatRows == 1


# --------------------------------------------------------------------- P2 Achse
def test_axis_labels_are_year_ends_and_the_start_is_today():
    from core.depletion_display import fan_axis_tick_text, fan_axis_year_labels

    axis = [str(2026 + t) for t in range(46)]  # 45 Perioden ab Stichtag 2026
    labels = fan_axis_year_labels(axis)
    assert labels[0] == "2026" and labels[1] == "2026" and labels[-1] == "2070"
    assert [int(x) for x in labels[1:]] == list(range(2026, 2071))  # eigene Rechnung: Ende Jahr t
    assert fan_axis_tick_text(labels, 0) == "heute" and fan_axis_tick_text(labels, 45) == "2070"


def _axis_strings(drawing) -> list[str]:
    from reportlab.graphics.shapes import Group, String

    out: list[str] = []

    def walk(node):
        if isinstance(node, String):
            out.append(node.text)
        for child in getattr(node, "contents", []) or []:
            walk(child)
        if isinstance(node, Group):
            for child in node.contents:
                walk(child)
    walk(drawing)
    return out


@pytest.mark.parametrize("with_field", [True, False])
def test_pdf_fan_axis_ends_with_the_horizon_year(with_field):
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    n = 46
    axis = [str(2026 + t) for t in range(n)]
    p50 = [1_000_000.0 + 1000 * t for t in range(n)]
    fan = {"time_axis": axis, "p5": p50, "p10": p50, "p25": p50, "p50": p50, "p75": p50, "p90": p50,
           "p95": p50}
    if with_field:
        from core.depletion_display import fan_axis_year_labels

        fan["axis_year_labels"] = fan_axis_year_labels(axis)
    texts = _axis_strings(build_mc_paths_drawing(fan, [], currency="CHF"))
    assert "2071" not in texts, texts
    assert "2070" in texts and "heute" in texts
    assert fan["time_axis"] == axis and fan["p50"] == p50  # Daten nicht verschoben


def test_report_fan_from_artifact_carries_the_year_end_axis():
    from services.monte_carlo_paths import report_fan_from_artifact

    labels = list(range(2026, 2072))
    series = list(range(100, 100 + len(labels)))
    payload = {"monte_carlo": {"year_labels": labels, "simulations": 1000, "horizon_years": 45,
                               **{f"target_{q}_series_rappen": series
                                  for q in ("p5", "p10", "p25", "p50", "p75", "p90", "p95")}}}
    fan = report_fan_from_artifact(payload)
    assert fan["time_axis"] == [str(x) for x in labels]
    assert fan["axis_year_labels"][-1] == "2070" and fan["axis_year_labels"][0] == "2026"
    assert len(fan["axis_year_labels"]) == len(fan["time_axis"])


@pytest.mark.parametrize("rows,fit", [(5, 4), (6, 5), (3, 2), (8, 7)])
def test_head_keeping_table_never_leaves_one_row_for_the_next_page(rows, fit):
    """Umbruchregel direkt: passt alles bis auf die letzte Zeile, wandern zwei
    Zeilen (mit wiederholtem Kopf) auf die Folgeseite -- oder, wenn dann der erste
    Teil zu kurz waere, die ganze Tabelle."""
    from services.pdf.fonts import MIN_ROWS_BEFORE_BREAK, HeadKeepingTable

    data = [["Kopf"]] + [[f"Zeile {i}"] for i in range(rows)]
    table = HeadKeepingTable(data, rowHeights=[20] * (rows + 1), repeatRows=1)
    parts = table.split(200, 20 * (fit + 1) + 1)
    if not parts:
        assert rows - MIN_ROWS_BEFORE_BREAK < MIN_ROWS_BEFORE_BREAK, rows
        return
    first, rest = (len(p._cellvalues) - 1 for p in parts)
    assert rest >= MIN_ROWS_BEFORE_BREAK and first >= MIN_ROWS_BEFORE_BREAK, (first, rest)
    assert first + rest == rows and parts[1]._cellvalues[0] == ["Kopf"]
