"""H-396 (Pruefer A1210c zu #1201): Auflagen nach der Nachpruefung.

Befund -> Fix (Kurzfassung; Einzelheiten im PR-Kommentar):

* A1210c-09 (P2) App und PDF zeigten im Depot-Check-Stress verschiedene
  Zahlen (−115 bp: App «−1.1 %», PDF «−1.2 %»), Ursache der Umweg
  ``bps/100*100``. Fix: App formatiert direkt aus den Basispunkten mit
  DERSELBEN Regel (AresRounding = core.presentation_rounding, HALF_UP);
  ebenso die Rueckfallanzeige der IST-Tabelle, die IST-Quote im
  Quotenfenster und die Bandanzeige (vorher ``toFixed``).
* A1210c-10 (P2) Vorzeichen-Farbregeln am Rohwert (Projektion SOLL − IST,
  Netto-Cashflow, SC-Total, Cashflow-Kachel). Fix: ``AresRounding.signTone``
  auf dem ANGEZEIGTEN Text; Waechter gegen Farbentscheide nach Vorzeichen.
* A1210c-16 (P3) Mutanten N11 (PDF ``_hypothetical_table``) und N12 (App
  Max-DD im Depot-Check-Stress) ueberlebten: Verhaltensfaelle −4/0/+5 bp,
  AST-Waechter statt Regex.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from models.mandates import Mandate

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"
ALL_BPS = list(range(-5000, 5001))


def _node(script: str) -> str:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _js_function(source: str, name: str) -> str:
    start = source.index(f"function {name}(")
    depth, i = 0, source.index("{", start)
    while True:
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        i += 1
        if depth == 0:
            return source[start:i]


def _plain(text: str) -> str:
    """Bildschirm-Typografie (U+2212, schmale/feste Leerzeichen) -> einfach."""
    return text.replace("\u2212", "-").replace("\u202f", " ").replace("\u00a0", " ")


def _rendered_dc_stress(scenarios: list) -> list[list[str]]:
    """dcRenderStressReplays aus ares-main-12.js mit dem echten Rundungsmodul:
    je Zeile [Rendite-Text, Rendite-Farbe, Max-DD-Text, Max-DD-Farbe]."""
    rounding = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    fns = "\n".join(_js_function(main, n) for n in ("fmtPct", "fmtSignedPct", "dcRenderStressReplays"))
    script = (
        rounding + "\nvar AresRounding=globalThis.AresRounding;\n"
        "function escapeHtml(v){return String(v==null?'':v);}\nfunction btStressCcy(){return '';}\n"
        "var el={innerHTML:''};var document={getElementById:function(){return el;}};\n" + fns
        + f"\ndcRenderStressReplays({{scenarios:{json.dumps(scenarios)}}});\n"
        r"""var rows=el.innerHTML.split('<tr>').slice(1).map(function(r){
  var cells=r.split('</td>');
  function pick(c){var m=/color:([^;]+);font-weight:600">([^<]*)$/.exec(c);return m?[m[2],m[1]]:null;}
  var a=pick(cells[2]),b=pick(cells[3]);return [a[0],a[1],b[0],b[1]];});
process.stdout.write(JSON.stringify(rows));""")
    return json.loads(_node(script))


# ---------------------------------------------------------------------------
# A1210c-09: App = PDF fuer jeden Wert von −5000 bis +5000 bp
# ---------------------------------------------------------------------------

def test_js_and_python_percent_from_bps_are_the_same_for_all_10001_values():
    from core.presentation_rounding import format_bps_loss_pct, format_bps_signed_pct, format_percent_bps
    rounding = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    out = json.loads(_node(rounding + f"\nvar R=globalThis.AresRounding;var b={json.dumps(ALL_BPS)};"
                           "process.stdout.write(JSON.stringify(b.map(function(x){return ["
                           "R.formatPercentBps(x,1,{signed:true}),R.formatPercentBps(-Math.abs(x),1)];})));"))
    out = [[_plain(a), _plain(b)] for a, b in out]
    assert [o[0] for o in out] == [format_bps_signed_pct(b, decimals=1) for b in ALL_BPS]
    assert [o[1] for o in out] == [format_bps_loss_pct(abs(b), decimals=1) for b in ALL_BPS]
    assert [o[0] for o in out] == [format_percent_bps(b, 1, signed=True) for b in ALL_BPS]
    # Bildschirm-Typografie: dieselben Ziffern wie Python mit typography="screen"
    assert json.loads(_node(rounding + "\nprocess.stdout.write(JSON.stringify(globalThis.AresRounding"
                            ".formatPercentBps(-115,1,{typography:'screen'})));")) == format_percent_bps(
        -115, 1, typography="screen")


def test_app_dc_stress_shows_the_pdf_numbers_for_all_10001_values():
    """Probe des Pruefers: −115 bp und −4055 bp; ueber alle Werte gleich dem PDF
    (services/pdf/components/stress_table.make_stress_table)."""
    from core.presentation_rounding import format_bps_loss_pct, format_bps_signed_pct
    rows = _rendered_dc_stress([{"label": "S", "period": "P", "cumulative_return_bps": b,
                                 "max_drawdown_bps": abs(b)} for b in ALL_BPS])
    assert len(rows) == len(ALL_BPS)
    assert [_plain(r[0]) for r in rows] == [format_bps_signed_pct(b, decimals=1) for b in ALL_BPS]
    assert [_plain(r[2]) for r in rows] == [format_bps_loss_pct(abs(b), decimals=1) for b in ALL_BPS]
    i115, i4055 = ALL_BPS.index(-115), ALL_BPS.index(-4055)
    assert _plain(rows[i115][0]) == "-1.2 %" and _plain(rows[i4055][0]) == "-40.6 %"
    assert _plain(rows[ALL_BPS.index(4055)][2]) == "-40.6 %"


def test_the_pdf_stress_table_shows_the_same_two_probe_values():
    from services.pdf.components.stress_table import make_stress_table
    table = make_stress_table([{"label": "S", "period": "P", "cumulative_return_bps": -115, "max_drawdown_bps": 4055}])
    row = table._cellvalues[1]
    assert "-1.2 %" in _plain(row[2].text) and "-40.6 %" in _plain(row[3].text)


# ---------------------------------------------------------------------------
# A1210c-16: N12 (App Max-DD) und N11 (PDF Hypothese) -- Verhaltensfaelle
# ---------------------------------------------------------------------------

def test_app_dc_stress_colours_follow_the_shown_text_for_return_and_max_dd():
    rows = _rendered_dc_stress([{"label": "S", "period": "P", "cumulative_return_bps": b, "max_drawdown_bps": d}
                                for b, d in ((-4, 4), (0, 0), (5, 5), (-5, 0), (4, 6))])
    assert [r[1] for r in rows] == ["var(--n5)", "var(--n5)", "var(--pos)", "var(--neg)", "var(--n5)"]
    # Max. Verlust: rot nur ab angezeigtem «−0.1 %» (4 bp -> 0.0 % neutral)
    assert [r[3] for r in rows] == ["var(--n5)", "var(--n5)", "var(--neg)", "var(--n5)", "var(--neg)"]


def test_app_dc_stress_without_a_drawdown_value_shows_no_number():
    rows = _rendered_dc_stress([{"label": "S", "period": "P", "cumulative_return_bps": -200, "max_drawdown_bps": None}])
    assert rows[0][2] == "—" and rows[0][3] == "var(--n5)"


@pytest.mark.parametrize("bps, red", [(-5, True), (-4, False), (0, False), (4, False), (5, False)])
def test_pdf_hypothetical_table_colour_follows_the_shown_percent(bps, red):
    """N11: Farbe am angezeigten Prozenttext, nicht am Rohbetrag (−4 bp -> 0.0 %)."""
    from core.presentation_rounding import format_bps_signed_pct
    from services.pdf.components.advisory_palette import COLOR_INK_MUTED, COLOR_STATUS_ROT, make_advisory_styles
    from services.pdf.documents.advisory_report import _hypothetical_table
    cell = {"status": "berechnet", "betrag_text": f"{bps * 1000:+d}", "prozent_text": format_bps_signed_pct(bps, decimals=1),
            "loss_rappen": bps * 1000, "bps": bps}
    table = _hypothetical_table({"referenzwaehrung": "CHF", "zeilen": [{"label": "H1", "soll": cell}]},
                                make_advisory_styles())
    want = COLOR_STATUS_ROT if red else COLOR_INK_MUTED
    style = table._cellvalues[1][2]
    got = style.style.textColor if hasattr(style, "style") else style[0].style.textColor
    assert got.hexval() == want.hexval()


# ---------------------------------------------------------------------------
# Waechter: eine Rundung aus bp, eine Farbregel
# ---------------------------------------------------------------------------

def _frontend_sources() -> list[Path]:
    reporting = [p for p in (FRONTEND / "reporting" / "src").rglob("*.ts*")
                 if p.suffix in (".ts", ".tsx") and ".test." not in p.name and "test" not in p.parent.parts]
    return sorted(p for p in FRONTEND.glob("*.js") if not p.name.endswith(".min.js")) + sorted(reporting)


# Prozentformatierer, die Basispunkte erwarten (App und Reporting).
_BPS_FORMATTERS = r"(?:fmtPct|fmtSignedPct|formatPercentBps|formatPpBps|fmtPp)"


def _first_arguments(line: str, names: str):
    """Erstes Argument jedes Aufrufs ``name(`` (Klammern ausgeglichen)."""
    for m in re.finditer(r"\b" + names + r"\(", line):
        depth, i, start = 0, m.end(), m.end()
        while i < len(line):
            c = line[i]
            if c in "([{":
                depth += 1
            elif c in ")]}":
                if depth == 0:
                    break
                depth -= 1
            elif c == "," and depth == 0:
                break
            i += 1
        yield line[start:i]


def test_no_percent_formatter_gets_bps_via_a_float_round_trip():
    """A1210c-09: kein ``x/100`` ... ``*100`` als Argument eines bp-Formatierers
    (Float-Umweg). Erlaubt nur ``Math.round(…*100)`` (ganze bp aus einer Quote)."""
    hits = []
    for path in _frontend_sources():
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for arg in _first_arguments(line, _BPS_FORMATTERS):
                if re.search(r"\*\s*100\b", arg) and not arg.strip().startswith("Math.round("):
                    hits.append(f"{path.name}:{no}")
    # tipDeltaFormat: berechnete Quote (Diagramm-Tooltip), kein gespeicherter bp-Wert.
    allowed = {"ares-main-12.js:" + str(n) for n, l in enumerate(
        (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8").splitlines(), 1) if "tipDeltaFormat:" in l}
    assert set(hits) <= allowed, sorted(set(hits) - allowed)


@pytest.mark.parametrize("line", ["fmtPct((b.ist_bps || 0)/100*100, 1)", "fmtSignedPct(ret*100,1)",
                                  "fmtPct(-Math.abs(dd*100),1)", "formatPercentBps(Number(x)/100 * 100, 1)"])
def test_the_float_round_trip_guard_catches_the_old_forms(line):
    assert any(re.search(r"\*\s*100\b", a) for a in _first_arguments(line, _BPS_FORMATTERS))


_SIGN_COLOUR = re.compile(
    r"(?:<|>|<=|>=)\s*-?0(?:\.0+)?\b[^;?\n]{0,12}\?[^:;\n]{0,60}"
    r"(?:--pos|--neg|--warn|#166534|#7f1d1d|status-rot|status-gruen|'pos'|'neg')")


def test_no_sign_colour_outside_the_one_rule_in_app_and_reporting():
    """A1210c-10: Farbentscheide nach Vorzeichen (``x<0?'var(--neg)'…``) nur
    ueber ``AresRounding.signTone``/``signToneColor`` auf dem angezeigten Text."""
    hits = []
    for path in _frontend_sources():
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _SIGN_COLOUR.search(line):
                hits.append(f"{path.name}:{no}: {line.strip()[:120]}")
    assert hits == []


@pytest.mark.parametrize("line", [
    "el.style.color=deltaChf>=0?'var(--pos)':'var(--warn)';",
    "metric('x',t,v<0?'var(--neg)':'var(--n8)')",
    "var statusTone = currentNet > 0 ? 'var(--pos)' : 'var(--n6)';",
    "color:'+(ret<0?'var(--neg)':'var(--pos)')",
])
def test_the_sign_colour_guard_catches_the_old_sites(line):
    assert _SIGN_COLOUR.search(line)


def test_the_four_reported_sites_decide_on_the_shown_text():
    m12 = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    m09 = (FRONTEND / "ares-main-09.js").read_text(encoding="utf-8")
    m10 = (FRONTEND / "ares-main-10.js").read_text(encoding="utf-8")
    assert "AresRounding.signTone(deltaText)" in m12 and "deltaChf" not in m12
    assert "AresRounding.signTone(formatSignedRappen(currentNet" in m12 and "currentNet > 0 ?" not in m12
    assert "net&&AresRounding.signTone(net)==='negative'?'var(--neg)'" in m09
    assert "recurringNetCashflowRappen<0?" not in m09
    assert "AresRounding.signToneColor(String(n-100)" in _js_function(m10, "calcSCTotal")
    assert "Math.abs(t-100)<0.5" not in m10


def test_python_pdf_colour_sites_have_no_sign_comparison():
    """A1210c-16 (N11): AST statt Regex -- in Funktionen, die eine Verlust-/
    Gewinnfarbe setzen, kein Vergleich mit 0 (``x < 0``, ``0 <= x``)."""
    colour_names = {"COLOR_STATUS_ROT", "COLOR_STATUS_GRUEN", "LOSS_COLOR_HEX", "GAIN_COLOR_HEX"}
    offenders = []
    for path in sorted((BACKEND / "services" / "pdf").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
            if not names & colour_names:
                continue
            for cmp in (n for n in ast.walk(fn) if isinstance(n, ast.Compare)):
                operands = [cmp.left, *cmp.comparators]
                if any(isinstance(op, (ast.Lt, ast.Gt, ast.LtE, ast.GtE)) for op in cmp.ops) and any(
                        isinstance(o, ast.Constant) and o.value == 0 and not isinstance(o.value, bool) for o in operands):
                    offenders.append(f"{path.relative_to(BACKEND).as_posix()}:{fn.name}:{cmp.lineno}")
    assert offenders == [], offenders


def test_python_guard_catches_mutant_n11():
    src = ("def _hypothetical_table(cell):\n    color = COLOR_STATUS_ROT if int(cell.get('loss_rappen') or 0) < 0"
           " else COLOR_INK_MUTED\n")
    fn = ast.parse(src).body[0]
    assert any(isinstance(n, ast.Compare) and isinstance(n.comparators[0], ast.Constant) for n in ast.walk(fn))


# ---------------------------------------------------------------------------
# Verhalten der vier App-Stellen (node, echtes Rundungsmodul)
# ---------------------------------------------------------------------------

def _signed_money_tone(rappen: int) -> list:
    rounding = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    return json.loads(_node(rounding + f"\nvar R=globalThis.AresRounding;var t=R.formatSignedMoneyMinor({rappen},'CHF',2,0,"
                            "{typography:'screen'});process.stdout.write(JSON.stringify([t,R.signTone(t),"
                            "R.signToneColor(t,{negative:'var(--warn)',neutral:'var(--n6)'})]));"))


@pytest.mark.parametrize("rappen, tone", [(-49, "neutral"), (0, "neutral"), (40, "neutral"), (-50, "negative"),
                                          (50, "positive")])
def test_rounded_amounts_take_the_tone_of_the_shown_text(rappen, tone):
    """−49 Rp zeigt «CHF 0»: neutral (vorher orange bzw. rot); ±50 Rp -> CHF ±1."""
    text, got, _colour = _signed_money_tone(rappen)
    assert got == tone, text


@pytest.mark.parametrize("values, colour", [
    (["50", "50", "0", "0", "0"], "var(--pos)"),
    (["50", "50", "0.4", "0", "0"], "var(--pos)"),     # 100.4 % -> angezeigt 100 %
    (["50", "50", "0.5", "0", "0"], "var(--neg)"),     # 100.5 % -> angezeigt 101 %
    (["50", "49", "0.5", "0", "0"], "var(--pos)"),     # 99.5 % -> angezeigt 100 %
    (["50", "49", "0.4", "0", "0"], "var(--n6)"),      # 99.4 % -> angezeigt 99 %
])
def test_sc_total_colour_follows_the_shown_total(values, colour):
    rounding = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    fn = _js_function((FRONTEND / "ares-main-10.js").read_text(encoding="utf-8"), "calcSCTotal")
    ids = ["sc-akt", "sc-obl", "sc-imm", "sc-liq", "sc-alt"]
    script = (rounding + "\nvar AresRounding=globalThis.AresRounding;\n"
              f"var vals={json.dumps(dict(zip(ids, values)))};var tot={{style:{{}},textContent:''}};\n"
              "var document={getElementById:function(id){return id==='sc-tot'?tot:{value:vals[id]};}};\n"
              + fn + "\ncalcSCTotal();process.stdout.write(JSON.stringify([tot.textContent,tot.style.color]));")
    text, got = json.loads(_node(script))
    assert got == colour, text


def test_band_percent_uses_the_one_rounding_rule():
    """formatBandPercent: HALF_UP wie AresRounding (vorher toFixed: 12.35 -> 12.3)."""
    rounding = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    fn = _js_function((FRONTEND / "ares-main-12.js").read_text(encoding="utf-8"), "formatBandPercent")
    cases = [1235, 1200, 1250, 5, 0, 10000, 1249]
    out = json.loads(_node(rounding + "\nvar AresRounding=globalThis.AresRounding;\n" + fn
                           + f"\nprocess.stdout.write(JSON.stringify({json.dumps(cases)}.map(formatBandPercent)));"))
    assert out == ["12.4%", "12%", "12.5%", "0.1%", "0%", "100%", "12.5%"]


# ---------------------------------------------------------------------------
# A1210c-12: Sperrgrund beim Nachdruck nach dem tatsaechlichen Grund
# A1210c-13: neue Bedeutung = neue Fassung (fund-series-record.v3)
# ---------------------------------------------------------------------------
from tests.test_pk36d_a1201c_review import _bind, _cause, _mutate, _rotate, _setup  # noqa: E402
from tests.test_pk36_nav_im_backtest import _run, sf  # noqa: E402,F401


@pytest.fixture
def _frozen(time_machine):
    from datetime import datetime, timezone
    time_machine.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc), tick=False)


def _message(res) -> str:
    blocked = res.get("blocked") or {}
    return str(blocked.get("message") or blocked.get("detail") or "")


@pytest.mark.parametrize("how", ["no_checksum", "old_record_version", "unkeyed_rehash", "foreign_key_id"])
def test_a_record_with_returns_but_without_a_valid_seal_names_the_seal(sf, _frozen, how):
    """Probe e02: die Renditen SIND gespeichert -- der Grund ist das Siegel."""
    from core.customer_terms import FUND_SERIES_BLOCK_TEXTS
    mid, known, _live = _setup(sf)
    res = _run(sf, mid, known_at=known, fund_replay=_mutate(_bind(sf, mid), how))
    assert _cause(res) == "not_reproducible"
    text = _message(res)
    assert "lassen sich nicht mehr prüfen (Siegel fehlt oder passt nicht)" in text, text
    assert "enthält die verwendeten Fondsrenditen nicht" not in text
    assert text.endswith(FUND_SERIES_BLOCK_TEXTS["not_reproducible_seal"].split("}", 1)[1])


def test_an_old_row_without_stored_returns_keeps_the_returns_text(sf, _frozen):
    mid, known, _live = _setup(sf)
    binding = _bind(sf, mid)
    binding[0] = binding[0][:5]  # Altbestand: Bindung ohne Rechengrundlage
    res = _run(sf, mid, known_at=known, fund_replay=binding)
    assert _cause(res) == "not_reproducible"
    assert "enthält die verwendeten Fondsrenditen nicht" in _message(res)


def test_a_key_outside_the_ring_tells_the_advisor_why(sf, _frozen, monkeypatch):
    from core.customer_terms import FUND_SERIES_SEAL_KEY_ADVISOR_TEXT
    mid, known, _live = _setup(sf)
    binding = _bind(sf, mid)
    _rotate(monkeypatch, keep_old=False)
    res = _run(sf, mid, known_at=known, fund_replay=binding)
    assert _cause(res) == "not_reproducible"
    assert res["blocked"].get("advisor_detail") == FUND_SERIES_SEAL_KEY_ADVISOR_TEXT
    assert "TENANT_MASTER_KEK_RETIRED" not in _message(res)  # interner Hinweis nicht im Kundentext


def test_the_sealed_record_has_its_own_version():
    from services.backtest_data import FUND_SERIES_RECORD_VERSION
    assert FUND_SERIES_RECORD_VERSION == "fund-series-record.v3"


def test_a_v2_record_is_not_replayed(sf, _frozen):
    """A1210c-13: ein Record mit der frueheren Kennung v2 (andere Bedeutung) ist
    nicht pruefbar -- auch wenn er neu gesiegelt wurde."""
    from tests.test_pk36d_a1201c_review import _reseal
    mid, known, _live = _setup(sf)
    binding = _bind(sf, mid)
    binding[0][5]["record"] = "fund-series-record.v2"
    _reseal(binding[0][5])
    res = _run(sf, mid, known_at=known, fund_replay=binding)
    assert _cause(res) == "not_reproducible" and "Siegel" in _message(res)


# ---------------------------------------------------------------------------
# Punkt 6 (Pruefer A1210c-18): Depot-Check-Kopf «CHF 1'000'000» vs. Start «CHF 100'000»
# Ergebnis: Testaufbau, kein Produktfehler (DepotCheckData im PR-Test fest 1 Mio.).
# ---------------------------------------------------------------------------
from tests.test_portfolio_generate_after_saa_recalc import session_factory  # noqa: E402,F401


@pytest.mark.timeout(300)
def test_depotcheck_header_wealth_is_the_backtest_start_on_a_real_mandate(session_factory):
    """Echter Mandatsaufbau (Foundation: Risikoprofil, Generate, Lauf, Bestand,
    gespeicherter Depot-Check): Kopf «Beratungsvermoegen» des Depot-Check-PDF und
    erster Punkt der Vermoegenskurve sind DERSELBE Betrag (Snapshot der Soll-
    Allokation), Bruch-Beleg 1/1 -- auch wenn der bewertete IST-Bestand abweicht
    (IST-Logik unberuehrt)."""
    from fractions import Fraction

    from models.allocation import TargetAllocation
    from routers.allocation import get_depot_check
    from routers.pdf_reports import _build_depotcheck_data
    from services import depot_check_snapshot as dca
    from tests.test_depot_e2e_snapshot_identity import _seed_with_holdings, _store_analysis
    from tests.test_pk36_nav_im_backtest import _classes

    _classes(session_factory)
    with session_factory() as s:
        mandate, advisor = _seed_with_holdings(s)
        _snapshot, created = _store_analysis(s, mandate, advisor)
        analysis = dca.load_depot_check_analysis(s, mandate, created["analysis_snapshot_id"])
        dc = _build_depotcheck_data(mandate, s, analysis=analysis)
        held = get_depot_check(mandate.id, analysis_snapshot_id=created["analysis_snapshot_id"], db=s,
                               current_user=advisor)["total_advisory_wealth_rappen"]  # App: IST-Depotwert
        ta = (s.query(TargetAllocation)
              .filter(TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1).one())
        snapshot = int(ta.advisory_wealth_at_generation_rappen)
    perf = dc.performance or {}
    assert perf.get("data_pending") is False and perf["value_basis"] == "amount"
    start_year, start = perf["wealth_path_rappen"][0]
    assert start_year == perf["start_year"] - 1  # Startpunkt = Ende des Vorjahres
    assert Fraction(start, dc.total_advisory_wealth_rappen) == 1
    assert start == snapshot
    assert held != snapshot  # nicht trivial: der bewertete IST-Bestand weicht ab (App-Anzeige IST)


def test_the_pr_fixture_no_longer_sets_a_different_header_wealth():
    src = (BACKEND / "tests" / "test_pk36_nav_im_backtest.py").read_text(encoding="utf-8")
    assert "total_advisory_wealth_rappen=1_000_000_00" not in src
