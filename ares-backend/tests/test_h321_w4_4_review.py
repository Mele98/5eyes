"""H-321 (Pruefer W4-4, #1173 «ACCEPTED mit Auflagen»): Achsen, Kundentexte und
Grenzregeln der Langlebigkeit.

P1-1 App-Achsen = axis_year_labels (wie PDF/Reporting), P1-2 Grund statt
«nicht simuliert», P2-1 Grenzen-Absatz nie allein, P2-2 Verzehr-Marke im Jahr
der Achse, P2-3 regelmaessige Marken, P2-4 tatsaechlicher Anteil statt «etwa»,
P2-6 eine Grenzregel fuer den Median, P2-8 Herkunft «Standard (keine
Firmeneinstellung)». Isoliert: keine Live-DB (Temp-DB nur im Foundation-Test).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from tests.test_w4_4_longevity_planning_quantile import (
    COUPLE, _last_survivor, _mandate, _oracle, _survival, clock,  # noqa: F401 (Fixture)
)

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "ares-desktop" / "frontend"


# ------------------------------------------------------------ P2-3 Marken ------

def _tick_years(start: int, columns: int) -> list[str]:
    from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels

    axis = fan_axis_year_labels([str(start + c) for c in range(columns)])
    return [axis[i] for i in fan_axis_tick_indices(axis)]


def test_axis_ticks_are_regular_steps_plus_start_and_end():
    # 2026-2074 (Fixture B, Paar mit Simulation): 10er-Schritte, Ende 2074.
    assert _tick_years(2026, 50) == ["2026", "2030", "2040", "2050", "2060", "2070", "2074"]
    # 2026-2045: 5er-Schritte.
    assert _tick_years(2026, 21) == ["2026", "2030", "2035", "2040", "2045"]
    # 2026-2031: jedes Jahr, jedes Jahr nur einmal (Spalte 0 und 1 sind beide 2026).
    assert _tick_years(2026, 7) == ["2026", "2027", "2028", "2029", "2030", "2031"]
    # Runde Marke zu nah am Ende entfaellt (2060 neben 2061).
    assert _tick_years(2026, 37) == ["2026", "2030", "2035", "2040", "2045", "2050", "2055", "2061"]


@pytest.mark.parametrize("columns", list(range(1, 102)))
def test_axis_ticks_never_crowd(columns):
    from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels

    axis = fan_axis_year_labels([str(2026 + c) for c in range(columns)])
    ticks = fan_axis_tick_indices(axis)
    assert ticks == sorted(set(ticks)) and (not ticks or ticks[-1] == columns - 1)
    assert columns <= 2 or ticks[0] == 0  # bei 2 Spalten (beide Startjahr) nur das Ende
    years = [int(axis[i]) for i in ticks]
    assert len(set(years)) == len(years)
    if len(years) > 2:
        step = min(b - a for a, b in zip(years[1:-1], years[2:-1])) if len(years) > 3 else None
        span = years[-1] - years[0]
        # Abstand zwischen zwei Marken mindestens 2/5 des Schritts bzw. 1 Jahr.
        assert min(b - a for a, b in zip(years, years[1:])) >= 1
        if step:
            assert all((b - a) * 5 >= 2 * step for a, b in zip(years, years[1:]))
            assert span // step + 1 <= 8 or step == 20


def test_pdf_fan_prints_exactly_the_server_ticks():
    from reportlab.graphics.shapes import String

    from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    time_axis = [str(2026 + c) for c in range(50)]
    axis = fan_axis_year_labels(time_axis)
    series = [100_000_00 + 1000 * c for c in range(50)]
    paths = {"time_axis": time_axis, "axis_year_labels": axis, "axis_tick_indices": fan_axis_tick_indices(axis),
             **{k: series for k in ("p5", "p10", "p25", "p50", "p75", "p90")}}
    texts = [item.text for item in build_mc_paths_drawing(paths, []).contents if isinstance(item, String)]
    years = [t for t in texts if re.fullmatch(r"20\d\d|heute", t)]
    assert years == ["heute", "2030", "2040", "2050", "2060", "2070", "2074"]  # H-325 N4: Stichtag «heute»
    # Ohne Server-Feld dieselbe Regel.
    del paths["axis_tick_indices"]
    texts = [item.text for item in build_mc_paths_drawing(paths, []).contents if isinstance(item, String)]
    assert [t for t in texts if re.fullmatch(r"20\d\d|heute", t)] == years


def test_report_fan_carries_axis_ticks():
    from services.monte_carlo_paths import report_fan_from_artifact

    labels = list(range(2026, 2076))
    mc = {"year_labels": labels, "simulations": 10, "seed": 1,
          **{f"target_{q}_series_rappen": [1000] * 50 for q in ("p5", "p10", "p25", "p50", "p75", "p90")}}
    fan = report_fan_from_artifact({"monte_carlo": mc})
    assert fan["axis_year_labels"][-1] == "2074"
    assert [fan["axis_year_labels"][i] for i in fan["axis_tick_indices"]] == [
        "2026", "2030", "2040", "2050", "2060", "2070", "2074"]


# ------------------------------------------------- P2-2 Verzehr-Marke ------

def test_depletion_marker_names_the_axis_year():
    from reportlab.graphics.shapes import String

    from core.depletion_display import fan_axis_year_labels, fan_depletion_note, fan_depletion_points
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    time_axis = [str(2026 + c) for c in range(30)]
    p50 = [100_000_00 - 5_000_00 * c for c in range(30)]  # Spalte 21 erstmals < 0
    paths = {"time_axis": time_axis, "axis_year_labels": fan_axis_year_labels(time_axis),
             **{k: p50 for k in ("p5", "p10", "p25", "p50", "p75", "p90")}}
    point = next(p for p in fan_depletion_points(paths) if p["key"] == "p50")
    assert point["index"] == 21 and point["year"] == paths["axis_year_labels"][21] == "2046"
    texts = [item.text for item in build_mc_paths_drawing(paths, []).contents if isinstance(item, String)]
    assert "Median aufgebraucht bis Ende 2046" in texts
    assert fan_depletion_note(paths).startswith("Vermögen im Median aufgebraucht bis Ende 2046")


# --------------------------------------------------- P2-4 Anteile ------

def _share(s: Fraction) -> int:
    return int((Decimal(s.numerator) * 100 / Decimal(s.denominator)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


@pytest.mark.parametrize("persons,client", [
    ([(65, "M")], None),
    ([(65, "M"), (63, "F")], COUPLE),
])
@pytest.mark.parametrize("bps", [5000, 8000, 9000])
def test_share_is_the_rounded_survival_at_the_year(clock, persons, client, bps):
    """Orakel (Fraction, unabhaengig): 100 * S(t) am Planungs- und am
    Vergleichsjahr, kaufmaennisch gerundet; Paar: letzte ueberlebende Person."""
    from services.mortality.horizon import longevity_planning_summary

    s = longevity_planning_summary(_mandate(bps), client=client, reference_year=2026)
    curves = [_survival(a, x) for a, x in persons]
    curve = curves[0] if len(curves) == 1 else _last_survivor(curves)
    t_plan = s["planning_year"] - 2026
    t_cmp = s["comparison_year"] - 2026
    assert t_plan == _oracle(persons, Fraction(bps, 10000))
    assert s["planning_share_longer_pct"] == _share(curve[t_plan])
    assert s["comparison_share_longer_pct"] == _share(curve[t_cmp])


def test_share_values_of_the_review():
    """Werte des Pruefers (H-321 P2-4)."""
    from services.mortality.horizon import longevity_planning_summary

    s = longevity_planning_summary(_mandate(8000), client=COUPLE, reference_year=2026)
    assert (s["planning_share_longer_pct"], s["comparison_share_longer_pct"]) == (19, 46)
    s = longevity_planning_summary(_mandate(9000), client=None, reference_year=2026)
    assert (s["planning_year"], s["planning_share_longer_pct"], s["comparison_share_longer_pct"]) == (2057, 9, 49)


def test_lines_state_the_share_never_etwa(clock):
    from core.customer_terms import longevity_lines
    from services.mortality.horizon import longevity_planning_summary

    single = longevity_lines(longevity_planning_summary(_mandate(8000), client=None, reference_year=2026))
    # H-325 N6: S(t) = Anteil, der den Geburtstag im Planungsjahr erlebt; H-330 H1:
    # mit dem Alter in diesem Jahr (Geburtsjahre 1961 bzw. 1963).
    assert single[0] == ("Planungshorizont: bis Ende 2055 (80-%-Wert). 16 von 100 Personen Ihres Alters und "
                         "Geschlechts werden nach der verwendeten Sterbetafel im Jahr 2055 noch 94 Jahre alt.")
    couple = longevity_lines(longevity_planning_summary(_mandate(5000), client=COUPLE, reference_year=2026))
    assert couple[0] == ("Planungshorizont: bis Ende 2055 (Median). Bei 46 von 100 Paaren Ihres Alters und "
                         "Geschlechts erlebt nach der verwendeten Sterbetafel mindestens eine Person im Jahr "
                         "2055 noch ihren Geburtstag (94 bzw. 92 Jahre).")
    assert not any("etwa" in line for line in single + couple)
    # Altbestand ohne Anteil: kein Satz statt einer Naeherung.
    assert longevity_lines({"planning_year": 2055, "planning_basis": "firm", "planning_quantile_bps": 5000}) == [
        "Planungshorizont: bis Ende 2055 (Median)."]


# ------------------------------------------- P1-2 Grund statt «nicht simuliert» ------

def test_missing_comparison_year_says_why(clock):
    from core.customer_terms import longevity_lines
    from services.mortality.horizon import longevity_planning_summary

    s = longevity_planning_summary(_mandate(5000), client=COUPLE, reference_year=2026)
    assert (s["planning_year"], s["comparison_year"]) == (2055, 2059)
    s["depletion"] = {"horizon_end_year": 2055, "items": [
        {"year": 2055, "pct": 7, "depleted_paths": 70, "paths": 1000, "probability_text": "7 %"},
        {"year": 2059, "pct": None, "depleted_paths": 70, "paths": 1000, "lower_bound_pct": 7}]}
    lines = longevity_lines(s)
    # H-325 N5 / C-H333-01: Gegenstand, gezaehlte Verlaeufe, Weg zum Wert.
    assert lines[2:] == [
        "Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2055: 7 %.",
        "Bis Ende 2055 ist das Vermögen der Anlagestrategie in 70 von 1'000 simulierten Verläufen "
        "aufgebraucht; die Jahre danach bis Ende 2059 sind nicht simuliert; mit dem Planungsstandard "
        "80-%-Wert reicht die Simulation bis Ende 2059.",
    ]
    # Nie ein nacktes «nicht simuliert»: nur mit Gegenstand und Zeitraum (C-H333-01).
    assert all("nicht simuliert" not in line or "die Jahre danach bis Ende 2059" in line for line in lines)


# ------------------------------------------------- P2-6 Grenzregel ------

def _legacy_strict_median(age: int, sex: str) -> int:
    """Bisherige Einzelregel (strikt < 0.5), als Pin der Bitgleichheit."""
    from services.mortality.bfs import BFS_PERIOD_TABLE as table

    survival = 1.0
    for k in range(table.max_age - age):
        survival *= max(0.0, 1.0 - float(table.qx(age + k, sex)))
        if survival < 0.5:
            return max(1, k + 1)
    return max(1, table.max_age - age + 1)


def test_single_median_is_bit_identical_on_the_table():
    from services.mortality.horizon import _bfs_death_age_offset

    for age in range(0, 126):
        for sex in ("M", "F"):
            assert _bfs_death_age_offset(age, sex) == _legacy_strict_median(age, sex), (age, sex)


def test_single_median_counts_the_boundary_as_reached(monkeypatch):
    """S(t) = 0.5 genau: Median = t (<= wie Quantil und Paar), nicht t + 1."""
    from services.mortality import horizon as h

    monkeypatch.setattr(h, "person_survival_curve", lambda age, sex: [1.0, 0.75, 0.5, 0.25, 0.0])
    assert h._bfs_death_age_offset(70, "M") == 2
    assert h._median_household_offset([(70, "M")]) == 2
    assert h._median_household_offset([(70, "M")]) == h.quantile_offset_from_survival([1.0, 0.75, 0.5, 0.25, 0.0], 0.5)


# ---------------------------------------------- P2-8 Herkunft ohne Firma ------

def test_mandate_without_firm_shows_the_default_origin(clock):
    from core.customer_terms import LONGEVITY_DEFAULT_SOURCE_TEXT, longevity_advisor_lines, longevity_lines
    from services.mortality.horizon import LONGEVITY_QUANTILE_DEFAULT_NO_FIRM, longevity_planning_summary

    s = longevity_planning_summary(_mandate(tenant=False), client=COUPLE, reference_year=2026)
    assert s["firm_quantile_source"] == "default" and s["firm_quantile_bps"] == 5000
    assert LONGEVITY_QUANTILE_DEFAULT_NO_FIRM in s["reason_codes"]
    assert "Standard (keine Firmeneinstellung)" in LONGEVITY_DEFAULT_SOURCE_TEXT
    # H-325 N7: Beratersicht (App) und Daten des Laufs, nie das Kundendokument.
    assert longevity_advisor_lines(s) == [LONGEVITY_DEFAULT_SOURCE_TEXT]
    assert not any("Firmeneinstellung" in line for line in longevity_lines(s))
    firm = longevity_planning_summary(_mandate(5000), client=COUPLE, reference_year=2026)
    assert firm["firm_quantile_source"] == "firm" and firm["reason_codes"] == []
    assert not any("Firmeneinstellung" in line for line in longevity_lines(firm) + longevity_advisor_lines(firm))


def test_default_origin_code_is_registered():
    from core.reason_codes import ReasonCode
    from services.mortality.horizon import LONGEVITY_QUANTILE_DEFAULT_NO_FIRM

    assert ReasonCode.LONGEVITY_QUANTILE_DEFAULT_NO_FIRM.value == LONGEVITY_QUANTILE_DEFAULT_NO_FIRM


# --------------------------------------------- P2-1 Grenzen nie allein ------

def test_limits_stay_with_the_longevity_lines():
    from reportlab.platypus import KeepTogether, Paragraph

    from services.pdf.documents.advisory_report import _longevity_flowables, make_advisory_styles

    longevity = {"lines": ["Planungshorizont: bis Ende 2055 (Median)."], "limit_lines": ["Periodentafel.", "Paar."]}
    out = _longevity_flowables(longevity, make_advisory_styles())
    assert len(out) == 1 and isinstance(out[0], KeepTogether)
    texts = [f.text for f in out[0]._content if isinstance(f, Paragraph)]
    assert texts[0] == "Planungshorizont: bis Ende 2055 (Median)."
    assert texts[-1].startswith("<b>Grenzen der Lebensdauer-Annahme:</b>")
    source = (ROOT / "ares-backend" / "services" / "pdf" / "documents" / "advisory_report.py").read_text(encoding="utf-8")
    assert "limits=True" not in source and source.count("_longevity_flowables(") == 2


def _fan_paths(columns: int = 30) -> dict:
    from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels

    time_axis = [str(2026 + c) for c in range(columns)]
    p50 = [100_000_00 - 5_000_00 * c for c in range(columns)]
    axis = fan_axis_year_labels(time_axis)
    return {"time_axis": time_axis, "axis_year_labels": axis, "axis_tick_indices": fan_axis_tick_indices(axis),
            **{k: p50 for k in ("p5", "p10", "p25", "p50", "p75", "p90")}}


def test_fan_keeps_its_height_with_longevity_lines():
    """H-325 N1 (ersetzt H-321 P2-1 «flacher»): der Faecher bleibt 85 mm hoch,
    auch mit den Lebensdauer-Zeilen (gemessen: B 25 / A 23 Seiten wie vor W4-4)."""
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.units import mm

    from services.pdf.documents import advisory_report as ar

    def height(mc):
        out = ar._build_goals_flowables({"goals": [], "monte_carlo_paths": mc}, ar.make_advisory_styles())
        return next(f for f in out if isinstance(f, Drawing)).height

    assert ar.FAN_HEIGHT_MM == 85 and not hasattr(ar, "FAN_HEIGHT_WITH_LONGEVITY_MM")
    assert height(_fan_paths()) == pytest.approx(85 * mm)
    assert height({**_fan_paths(), "longevity": {"lines": ["x"]}}) == pytest.approx(85 * mm)


def test_depletion_marker_text_never_sits_on_a_goal_label():
    """Bild B (P50): «Median aufgebraucht bis Ende 2051» lag auf «Einkommensbrücke
    Pension». Die Marke weicht aus (andere Seite bzw. hoeher)."""
    from reportlab.graphics.shapes import String
    from reportlab.lib.units import mm
    from reportlab.pdfbase.pdfmetrics import stringWidth

    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    paths = _fan_paths()
    falling = [100_000_00 - 9_000_00 * c for c in range(30)]  # Spalte 12 erstmals < 0
    paths.update({k: falling for k in ("p5", "p10", "p25", "p50", "p75", "p90")})
    goals = [{"goal_id": "g", "label": "Einkommensbrücke Pension", "target_amount_rappen": 1_000_00,
              "target_date": "2036-12-31", "status": "knapp"}]
    drawing = build_mc_paths_drawing(paths, goals)
    texts = [i for i in drawing.contents if isinstance(i, String)]

    def box(item):
        w = stringWidth(item.text, item.fontName, item.fontSize)
        x0 = item.x if item.textAnchor == "start" else item.x - w
        return x0, x0 + w, item.y

    assert any(i.text == "Einkommensbrücke Pension" for i in texts)
    marker = next(i for i in texts if i.text.startswith("Median aufgebraucht"))
    mx0, mx1, my = box(marker)
    for item in texts:
        if item is marker or item.fontSize != 7 or not item.text.strip() or re.fullmatch(r"20\d\d", item.text):
            continue
        x0, x1, y = box(item)
        assert not (abs(y - my) < 3 * mm and mx0 < x1 and x0 < mx1), item.text


# ---------------------------------------------------- P1-1 App-Achsen ------

def _node(script: str, names: tuple[str, ...], prelude: str = "") -> object:
    node = shutil.which("node")
    if not node:
        pytest.skip("node nicht verfuegbar")
    from tests.monolith_source import read_frontend_sources

    bundle = read_frontend_sources()
    parts = []
    for name in names:
        match = re.search(r"\nfunction " + name + r"\(", bundle)
        assert match, name
        start = match.start() + 1
        i, depth = bundle.index("{", start) + 1, 1
        while depth:
            depth += {"{": 1, "}": -1}.get(bundle[i], 0)
            i += 1
        parts.append(bundle[start:i])
    consts = (re.search(r"\nvar FAN_AXIS_MAX_TICKS=[^\n]*", bundle).group(0)
              + re.search(r"\nvar FAN_AXIS_TODAY_LABEL=[^\n]*", bundle).group(0))
    program = (prelude + consts + "\n" + "\n".join(parts)
               + "\nconsole.log(JSON.stringify((function(){" + script + "})()));")
    with tempfile.TemporaryDirectory() as tmp:
        script_path = Path(tmp) / "axis.js"
        script_path.write_text(program, encoding="utf-8")
        out = subprocess.run([node, str(script_path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


AXIS_FUNCS = ("_axisYearOf", "projectionAxisYearLabels", "projectionAxisTickIndices", "_serverAxisSource",
              "projectionChartAxis", "projectionAxisTickText", "applyProjectionYearAxis")


def test_app_axis_rule_equals_python():
    from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels

    cases = [[str(start + c) for c in range(n)] for start in (2026, 2031) for n in range(1, 102)]
    cases.append(["2026", "x", "2028"])
    out = _node(
        "var cases=" + json.dumps(cases) + ";return cases.map(function(l){var a=projectionAxisYearLabels(l);"
        "return [a,projectionAxisTickIndices(a)];});", AXIS_FUNCS)
    expected = [[fan_axis_year_labels(c), fan_axis_tick_indices(fan_axis_year_labels(c))] for c in cases]
    assert out == expected


def _chart_prelude(server: str) -> str:
    return ("var strategyState=" + server + ";\n"
            "function projectionAgeAxisLabel(l){return [String(l),(Number(l)-1961)+' J.'];}\n")


def _chart_script(ages: str) -> str:
    return (
        "var chart={data:{labels:[]},options:{scales:{x:{ticks:{autoSkip:true,maxTicksLimit:12}}},plugins:{tooltip:{}}}};"
        "for(var y=2026;y<=2075;y++)chart.data.labels.push(String(y));"
        "applyProjectionYearAxis(chart,{ages:" + ages + "});"
        "var cb=chart.options.scales.x.ticks.callback,shown=[];"
        "for(var i=0;i<chart.data.labels.length;i++){var v=cb(i,i);if(v!=null)shown.push(v);}"
        "return {shown:shown,auto:chart.options.scales.x.ticks.autoSkip,limit:chart.options.scales.x.ticks.maxTicksLimit||null,"
        "title:chart.options.plugins.tooltip.callbacks.title([{dataIndex:49}]),"
        "title0:chart.options.plugins.tooltip.callbacks.title([{dataIndex:0}])};"
    )


def test_app_axis_ends_with_the_horizon_sentence_year():
    """Fixture B: year_labels 2026-2075, Satz «bis Ende 2074» -> letzte Marke 2074."""
    out = _node(_chart_script("false"), AXIS_FUNCS, _chart_prelude("null"))
    # H-325 N4: die erste Marke ist der Stichtag, «heute».
    assert out == {"shown": ["heute", "2030", "2040", "2050", "2060", "2070", "2074"], "auto": False, "limit": None,
                   "title": "Ende 2074", "title0": "heute (2026)"}
    ages = _node(_chart_script("true"), AXIS_FUNCS, _chart_prelude("null"))
    assert ages["shown"][-1] == ["2074", "113 J."] and ages["shown"][0] == ["heute", "65 J."]


def test_app_axis_reads_the_server_field_when_it_matches():
    """Server-Feld vor Regel: markierte Werte zeigen, dass monte_carlo.axis_year_labels
    gelesen wird (gekuerzte Achse: Praefix, Marken nach der Regel)."""
    years = list(range(2026, 2076))
    server = {"allocation": {"monte_carlo": {"year_labels": years, "axis_year_labels": [f"S{y}" for y in years],
                                             "axis_tick_indices": [0, 49]}}}
    out = _node(_chart_script("false"), AXIS_FUNCS, _chart_prelude(json.dumps(server)))
    assert out["shown"] == ["heute", "S2075"] and out["title"] == "Ende S2075"
    other = {"allocation": {"monte_carlo": {"year_labels": [y + 1 for y in years],
                                            "axis_year_labels": [f"S{y}" for y in years], "axis_tick_indices": [0]}}}
    assert _node(_chart_script("false"), AXIS_FUNCS, _chart_prelude(json.dumps(other)))["shown"][-1] == "2074"


def test_app_runway_beyond_horizon_names_the_year_end():
    out = _node("return [projectionRunwayInfo([100,90,80],['2026','2027','2028']).label,"
                "projectionRunwayInfo([100,0,0],['2026','2027','2028']).label,"
                "projectionRunwayInfo([100,-1,-2],['2026','2027','2028']).label];",
                ("projectionEndOfYearText", "projectionRunwayInfo"))
    # H-325 N3: strikt < 0 wie Kachel und Faecher; Jahr der Achse «bis Ende JJJJ».
    assert out == ["> Ende 2027", "> Ende 2027", "bis Ende 2026 / 1 J."]


def test_frontend_axes_never_print_year_labels():
    """Waechter: Achsen-Callbacks gibt es nur im Achsen-Modul; die drei
    Projektionsgrafiken haengen daran, keine Achse beschriftet year_labels."""
    from tests.monolith_source import read_frontend_sources

    for path in FRONTEND.glob("*.js"):
        text = path.read_text(encoding="utf-8")
        hits = re.findall(r"ticks\.callback\s*=", text)
        assert not hits or path.name == "goal-analysis-integrity.js", path.name
        assert not re.search(r"ticks\s*:\s*\{[^}]*callback[^}]*year_labels", text), path.name
    main09 = (FRONTEND / "ares-main-09.js").read_text(encoding="utf-8")
    for chart in ("ist", "aaCurrent", "opt"):
        assert re.search(r"if\(charts\." + chart + r"\)applyProjectionYearAxis\(charts\." + chart + r"[,)]", main09), chart
    assert "applyProjectionYearAxis(charts.ist,{ages:true})" in main09
    assert "return projectionAgeAxisLabel(lbl);" not in main09
    bundle = read_frontend_sources()
    runway = bundle[bundle.index("function projectionRunwayInfo("):]
    runway = runway[:runway.index("\nfunction ", 10)]
    assert "projectionEndOfYearText(labels[labels.length-1])" in runway
    chart_tsx = (FRONTEND / "reporting" / "src" / "components" / "MonteCarloPathsChart.tsx").read_text(encoding="utf-8")
    assert "paths.axis_tick_indices" in chart_tsx and "paths.axis_year_labels" in chart_tsx


def test_engine_monte_carlo_carries_the_axis_fields(tmp_path):
    """Die App-Payload (monte_carlo) traegt Achse und Marken aus derselben
    Quelle wie PDF/Reporting; Datenlabels unveraendert (Jahresanfang)."""
    from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels
    from services.portfolio_engine import generate_target_allocation
    from tests.test_w4_4_longevity_planning_quantile import _foundation

    engine, s, adv, mandate = _foundation(tmp_path)
    try:
        mc = generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)["monte_carlo"]
        assert mc["year_labels"][0] == mc["start_year"] and len(mc["year_labels"]) == mc["horizon_years"] + 1
        assert mc["axis_year_labels"] == fan_axis_year_labels(mc["year_labels"])
        assert mc["axis_tick_indices"] == fan_axis_tick_indices(mc["axis_year_labels"])
        assert mc["axis_year_labels"][-1] == str(mc["year_labels"][-1] - 1)
    finally:
        s.close()
        engine.dispose()
