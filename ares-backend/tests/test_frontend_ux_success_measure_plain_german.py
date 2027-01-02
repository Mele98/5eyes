"""UX-1 (UX-Audit Befunde 8 + 14): eine Erfolgskennzahl, klientenfaehiges Deutsch.

Befund 8: Zielerreichung erschien unter vier Massen (Median-Erreichung,
"P", "Pfaderfolg", Score) ohne Definition. Jetzt traegt die
Erfolgswahrscheinlichkeit die Ampel, der Median-Erreichungsgrad ist korrekt
als Median benannt (das Payload hat KEIN P25-Erreichungsfeld; P25 betrifft nur
den Fehlbetrag) und die Ampel-Schwellen sind sichtbar erklaert.

Befund 14: Engine-Jargon/Englisch ("Reasoning-Trace", "Sensitivity-Analyse",
"Shadow", "Constraint", "Slack", "Goal-Driver", "Risky Fraction", "Headroom",
"Advisory-Basis", "Event(s)", hart codiert "7J-Projektion", "Mulvey/Ziemba")
ist durch deutsche Begriffe ersetzt; Audit-Fusszeile und Vergleichsmethode
liegen in details.tech und sind im Consulting-Modus ausgeblendet.

Reine Anzeige-Vertraege -- keine Rechenlogik.
"""
import json
import re
import subprocess
from pathlib import Path
from tests.monolith_source import read_monolith_bundle  # H3/I-04: inkl. ausgelagerter Teile

HTML_PATH = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares.html"


# renderGoalAchievementSollIst liegt seit GOAL-ANALYSIS-INTEGRITY-001 im
# Skriptmodul neben dem Monolithen (Monolith-Budget); gleicher Vertrag.
GOAL_MODULE_PATH = HTML_PATH.parent / "goal-analysis-integrity.js"


def _html() -> str:
    return read_monolith_bundle() + chr(10) + GOAL_MODULE_PATH.read_text(encoding="utf-8")


def _function_source(html: str, name: str) -> str:
    match = re.search(r"function " + re.escape(name) + r"\(", html)
    assert match, name
    i = html.index("{", match.end())
    depth, j = 1, i + 1
    while depth:
        if html[j] == "{":
            depth += 1
        elif html[j] == "}":
            depth -= 1
        j += 1
    return html[match.start():j]


def test_old_engine_jargon_is_gone_from_visible_labels():
    html = _html()
    for old in (
        ">Reasoning-Trace</summary>",
        ">Sensitivity-Analyse</summary>",
        ">Goal-Driver (Shortfall-Beitrag, gemeinsamer Pfad)</summary>",
        "<th>Shadow</th>",
        "<th>Constraint</th>",
        "<th>Slack</th>",
        "<th>Beitrag (milli)</th>",
        "{label:'Risk Budget'",
        "{label:'Risky Fraction'",
        "'Headroom '",
        "7J-Projektion",
        "Advisory-Basis",
        "' Event(s)'",
        "Mulvey",
        "'Shadow konvergiert'",
        "L(w*)",
        "Zielerreichung (Entscheidungsmodell)",
        "Pfaderfolg ",
    ):
        assert old not in html, old


def test_new_plain_german_labels_are_present():
    html = _html()
    for new in (
        ">Herleitung</summary>",
        ">Was-w&auml;re-wenn</summary>",
        ">Treiber der Zielabweichung</summary>",
        "<th>Vergleichsmethode</th>",
        "<th>Grenze</th>",
        ">Spielraum</th>",
        "{label:'Risikobudget'",
        "{label:'Risikobehafteter Anteil'",
        "mit tausenden simulierten Marktverläufen",
    ):
        assert new in html, new


def test_success_probability_is_the_single_defined_primary_measure():
    html = _html()
    assert (
        "var GOAL_SUCCESS_PROBABILITY_TOOLTIP='Anteil der simulierten Verl\\u00e4ufe, "
        "in denen das Ziel vollst\\u00e4ndig erreicht wird';"
    ) in html
    # P5c / N-930-01: keine Ampel 70/45 mehr; die Legende beschreibt den M-3-Status.
    assert "45\\u201369 % knapp" not in html
    # zielwk2 (CIO 5): die Legende (Zielniveau je Haertegrad) kommt vom Server.
    assert "70 % gut" not in html and "GOAL_AMPEL_LEGEND_TEXT" not in html
    assert "function goalStatusLegendText(rows)" in html and "status_legend" in html
    soll_ist = _function_source(html, "renderGoalAchievementSollIst")
    assert "Erfolgs-Wkt. SOLL" in soll_ist
    assert "path_success_rate_pct" in soll_ist
    # Median ist Median, nicht P25: der Erreichungsgrad wird so benannt; P25
    # gehoert nur zum Fehlbetrag (pessimistic_shortfall_rappen, P25-Pfad).
    assert "Erreichungsgrad (Median)" in soll_ist
    assert "(P25)" in soll_ist
    assert "Erreichungsgrad im ung" not in soll_ist
    assert "goalAmpelLegendHtml(soll)" in soll_ist  # zielwk2: Legende aus den Zeilen (Server)
    assert "goalStatusView(g).tone" in soll_ist  # SOLL-Farbe nur aus M-3
    mc_goals = _function_source(html, "buildMonteCarloGoalsHtml")
    assert "success>=70" not in mc_goals  # Simulation ohne eigene Ampel
    assert "goalAmpelLegendHtml(" not in mc_goals


def test_technical_details_are_collapsed_and_hidden_in_consulting():
    html = _html()
    assert '<details class="tech" id="opt-tech-details"' in html
    assert '<details class="tech" id="method-comparison-tech">' in html
    assert "<summary>Technische Details</summary>" in html
    assert 'html[data-presentation-mode="consulting"] details.tech,' in html
    assert 'html[data-presentation-mode="consulting"] #al-method-comparison-panel{display:none!important;}' in html
    # Audit-Fusszeile liegt im details-Element.
    tech = html[html.index('id="opt-tech-details"'):]
    tech = tech[: tech.index("</details>")]
    assert 'id="opt-audit-footer"' in tech


def _run_horizon(result: dict, sim) -> str:
    fn = _function_source(_html(), "engineProjectionHorizonSub")
    script = fn + "\nprocess.stdout.write(engineProjectionHorizonSub(" + json.dumps(result) + "," + json.dumps(sim) + "));"
    out = subprocess.run(["node", "-e", script], capture_output=True, timeout=10, check=False)
    assert out.returncode == 0, out.stderr.decode("utf-8", "replace")
    return out.stdout.decode("utf-8")


def test_projection_horizon_comes_from_payload_not_hardcoded():
    assert "Prognosehorizont 23 Jahre" in _run_horizon({"projection_horizon": {"years": 23}}, None)
    assert "Prognosehorizont 12 Jahre" in _run_horizon({}, {"horizon_years": 12})
    neutral = _run_horizon({}, None)
    assert "Jahre" not in neutral and "Erwartung p.a." in neutral


def test_review_cockpit_status_comes_only_from_m3():
    """P5c / N-930-01 (CTO 2026-11-21): rvGoalProbBadge (Ampel 70/45) und
    goalAchievabilityStatusLabel (eigene Woerter) entfallen; Wort und Farbe
    kommen aus goalStatusView (Server-Tabelle GOAL_STATUS_DISPLAY)."""
    html = _html()
    assert "function rvGoalProbBadge(" not in html
    assert "function goalAchievabilityStatusLabel(" not in html
    assert "function goalSuccessAmpel(" not in html
    review = _function_source(html, "renderReviewGoalAchievability")
    assert "goalAmpelLegendHtml(rows)" in review
    # zielwk2 (CIO 5): Statusschwelle nur aus der Payload (status_legend), kein
    # zweiter Tooltip-Text im Frontend.
    assert "GOAL_STRATEGY_LEVEL_TOOLTIP" not in html and "row.status_legend" in review
    assert "goalStatusView(row)" in review
    assert 'class="goal-ampel-legend"' in html
