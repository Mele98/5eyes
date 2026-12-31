"""H-365 Waechter: keine eigene Rundung einer Wahrscheinlichkeit oder eines Anteils.

Jede sichtbare Wahrscheinlichkeit und jeder Anteil laeuft ueber die eine Regel
(``core.presentation_rounding.probability_bps`` / ``share_probability_bps`` ->
``format_bps_as_probability``; App ``fmtProbBps``/``fmtProb``/``fmtMcProb``/
``fmtGoalSuccess``; React ``formatBpsAsProbability``). Gesucht wird repo-weit in
Produktcode (Python ``core``/``services``/``routers``/``schemas``, Classic-JS und
HTML der App, React-TS des Reportings):

* ``round(`` / ``int(round(`` (AST, auch mehrzeilig), Format-Spezifikation
  ``{x:.0f}``/``{x:.0%}`` in f-Strings,
* ``Math.round(``, ``.toFixed(``, und ``fmtProbPct(<p>*100)`` (Float-Produkt),

wenn der Ausdruck oder sein Ziel (Zuweisung, Schluessel) eine Wahrscheinlichkeit
oder einen Anteil benennt (Wortliste ``_TOPIC``). Jede Ausnahme steht in der
Allowlist, gebunden an Datei, Funktion und SHA-256 des normalisierten Ausdrucks,
mit Grund. Eine geaenderte Stelle faellt aus der Allowlist (rot), ein verwaister
Eintrag ebenso.

Grenzen: Variablen ohne Themenwort im Namen (z. B. ``x = p; round(x*100)``)
erkennt der Waechter nicht; dafuer pruefen die Kanaltests in
``test_h365_probability_display_rule`` die sichtbaren Texte.
"""
from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "ares-backend"
FRONT = ROOT / "ares-desktop" / "frontend"

_TOPIC = re.compile(
    r"prob|success|erfolg|wkt|wahrsch|depletion|verzehr|downside|loss_?prob|share|anteil|chance|achiev|funded_ratio|quote",
    re.IGNORECASE,
)
_PY_DIRS = ("core", "services", "routers", "schemas")
_PY_SKIP = {"core/presentation_rounding.py"}
_JS_SKIP = re.compile(r"(^|/)(vendor|node_modules|dist|generated)/|\.min\.js$|presentation-rounding\.js$|"
                      r"presentationRounding\.ts$|\.test\.tsx?$|\.spec\.tsx?$|/test/|/__tests__/")


def _norm(text: str) -> str:
    return " ".join(text.split())


def _digest(text: str) -> str:
    return hashlib.sha256(_norm(text).encode("utf-8")).hexdigest()[:16]


# ── Python ────────────────────────────────────────────────────────────────


class _PyScan(ast.NodeVisitor):
    def __init__(self, rel: str, source: str):
        self.rel, self.source, self.stack, self.hits = rel, source, [], []
        self.context: list[str] = []

    def _func(self) -> str:
        return ".".join(self.stack) or "<module>"

    def visit_FunctionDef(self, node):  # noqa: N802
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):  # noqa: N802
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def _with_context(self, label: str, node):
        self.context.append(label)
        self.generic_visit(node)
        self.context.pop()

    def visit_Assign(self, node):  # noqa: N802
        self._with_context(" ".join(ast.get_source_segment(self.source, t) or "" for t in node.targets), node)

    def visit_AnnAssign(self, node):  # noqa: N802
        self._with_context(ast.get_source_segment(self.source, node.target) or "", node)

    def visit_AugAssign(self, node):  # noqa: N802
        self._with_context(ast.get_source_segment(self.source, node.target) or "", node)

    def visit_Return(self, node):  # noqa: N802
        self._with_context(self._func(), node)

    def visit_Dict(self, node):  # noqa: N802
        for key, value in zip(node.keys, node.values):
            label = key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else ""
            self.context.append(label)
            self.visit(value)
            self.context.pop()
            if key is not None:
                self.visit(key)

    def visit_keyword(self, node):  # noqa: N802
        self._with_context(node.arg or "", node)

    def _hit(self, node, kind: str):
        segment = ast.get_source_segment(self.source, node) or ""
        about = segment + " " + " ".join(self.context) + " " + self._func()
        if _TOPIC.search(about):
            self.hits.append({"file": self.rel, "func": self._func(), "kind": kind, "line": node.lineno,
                              "hash": _digest(segment), "source": _norm(segment)[:160]})

    def visit_Call(self, node):  # noqa: N802
        if isinstance(node.func, ast.Name) and node.func.id == "round":
            self._hit(node, "round")
        self.generic_visit(node)

    def visit_FormattedValue(self, node):  # noqa: N802
        spec = node.format_spec
        if spec is not None:
            text = "".join(v.value for v in spec.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
            if re.search(r"\.\d*[f%]$|^[0-9]*%$", text):
                self._hit(node, "format_spec")
        self.generic_visit(node)


def _python_hits() -> list[dict]:
    hits = []
    for top in _PY_DIRS:
        for path in sorted((BACKEND / top).rglob("*.py")):
            rel = path.relative_to(BACKEND).as_posix()
            if rel in _PY_SKIP or "/tests/" in rel or "__pycache__" in rel:
                continue
            source = path.read_text(encoding="utf-8")
            scan = _PyScan("ares-backend/" + rel, source)
            scan.visit(ast.parse(source))
            hits.extend(scan.hits)
    return hits


# ── JS / TS / HTML ────────────────────────────────────────────────────────

_JS_PATTERNS = (
    ("Math.round", re.compile(r"Math\.round\(")),
    ("toFixed", re.compile(r"\.toFixed\(")),
    ("float_pct", re.compile(r"fmtProbPct\([^;]*?\*\s*100\b")),
)
_JS_FUNC = re.compile(r"(?:^|\n)\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(|"
                      r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*=>)")


def _js_files() -> list[Path]:
    out = []
    for pattern in ("*.js", "*.html"):
        out += sorted(FRONT.glob(pattern))
    reporting = FRONT / "reporting" / "src"
    out += sorted(reporting.rglob("*.ts")) + sorted(reporting.rglob("*.tsx"))
    return [p for p in out if not _JS_SKIP.search(p.relative_to(ROOT).as_posix())]


def _scan_js(rel: str, text: str) -> list[dict]:
    """Treffer einer JS/TS/HTML-Quelle; Themenwort im Umfeld ODER im Funktionsnamen."""
    hits = []
    funcs = [(m.start(), m.group(1) or m.group(2)) for m in _JS_FUNC.finditer(text)]
    lines = text.splitlines()
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line) + 1
    for lineno, line in enumerate(lines, 1):
        if line.strip().startswith(("//", "*", "/*")):
            continue
        for kind, pattern in _JS_PATTERNS:
            for m in pattern.finditer(line):
                window = line[max(0, m.start() - 120): m.end() + 120]
                offset = offsets[lineno - 1] + m.start()
                func = next((name for start, name in reversed(funcs) if start <= offset), "<script>")
                if not (_TOPIC.search(window) or _TOPIC.search(func)):
                    continue
                hits.append({"file": rel, "func": func, "kind": kind, "line": lineno,
                             "hash": _digest(window), "source": _norm(window)[:160]})
    return hits


def _js_hits() -> list[dict]:
    hits = []
    for path in _js_files():
        hits.extend(_scan_js(path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")))
    return hits


# ── Allowlist: (Datei, Funktion, Art, Hash) -> Grund ──────────────────────
# Nur Rechen-/Sortier-/Eingabegroessen und Nicht-Anteile; nie eine sichtbare
# Wahrscheinlichkeit. Neue Stelle -> umstellen oder hier begruenden.

ALLOWLIST: dict[tuple[str, str, str, str], str] = {
    ('ares-desktop/frontend/ares-main-09.js', 'goalSuccessPct', 'Math.round', '5ac72d5da4f00b82'):
        'Ganzzahlige Ampel-/Balken-/Sortiergroesse; die sichtbare Zahl kommt aus goalSuccessBps/fmtGoalSuccess (H-365 A1)',
    ('ares-backend/core/goal_metric_contract.py', '_probability_ppm', 'round', '859f19ce8eb34bcc'):
        'Snapshot-Bindung (ppm, Hash/Vergleich), keine Anzeige',
    ('ares-backend/services/advisory_report.py', '_build_equity_sector_context', 'round', '4db320d353c5034c'):
        'Gewichtsanteil Aktien in bps (Portfolio-Gewicht, Anzeige ueber G7-Formatter), keine Wahrscheinlichkeit',
    ('ares-backend/services/advisory_report.py', '_build_positionen', 'round', 'c229f019c1f96f41'):
        'Positions-/Gruppengewicht in bps (Anzeige apportioniert, G7 bucketPctMap), keine Wahrscheinlichkeit',
    ('ares-backend/services/advisory_report.py', '_build_positionen', 'round', '52de1626e4f7122e'):
        'Positions-/Gruppengewicht in bps (Anzeige apportioniert, G7 bucketPctMap), keine Wahrscheinlichkeit',
    ('ares-backend/services/backtest_strategy.py', 'compound_sub_asset_wealth_path', 'round', 'dec74cda67f53548'):
        'Rappen-Betrag aus Gewicht (Rechengroesse), keine Anzeige',
    ('ares-backend/services/backtest_strategy.py', 'compound_wealth_path', 'round', 'dec74cda67f53548'):
        'Rappen-Betrag aus Gewicht (Rechengroesse), keine Anzeige',
    ('ares-backend/services/backtest_strategy.py', '_equity_share_bps', 'round', '99d7f925ad95cae3'):
        'Aktienquote in bps (Gewicht, Rechen-/Vergleichsgroesse), keine Wahrscheinlichkeit',
    ('ares-backend/services/backtest_strategy.py', '_strategy_equity_share_bps', 'round', '483e9b7ae24c6b2f'):
        'Aktienquote in bps (Gewicht, Rechen-/Vergleichsgroesse), keine Wahrscheinlichkeit',
    ('ares-backend/services/cost_disclosure.py', '_share', 'round', '23c4b4a060da4245'):
        'Kostenaufteilung in Rappen (Betrag), keine Anzeige eines Anteils',
    ('ares-backend/services/depot_check.py', '_fs_share_bps', 'round', 'e8854a3b309e078f'):
        'Depotgewicht in bps (Fondsmerkmal, Anzeige ueber G7-Formatter), keine Wahrscheinlichkeit',
    ('ares-backend/services/depot_check.py', 'compute_depot_check', 'round', '358fc9bbed363990'):
        'Depot-Gewichtsanteil in bps (Aktienquote/Abdeckung), Anzeige ueber G7-Formatter',
    ('ares-backend/services/depot_check.py', 'compute_depot_check', 'round', '038fadb5e2eca2db'):
        'Depot-Gewichtsanteil in bps (Aktienquote/Abdeckung), Anzeige ueber G7-Formatter',
    ('ares-backend/services/optimizer/goal_liabilities.py', '_build_wealth_target', 'round', 'ef15218902344aa2'):
        'Zielbetrag x Eintrittsfaktor in Rappen (Rechengroesse)',
    ('ares-backend/services/optimizer/goal_liabilities.py', '_build_einmalige_ausgabe', 'round', '58f805d5a8a9e038'):
        'Zielbetrag x Eintrittsfaktor in Rappen (Rechengroesse)',
    ('ares-backend/services/optimizer/goal_liabilities.py', '_recurring_outflow_note', 'round', 'ff319e5ab6294572'):
        'Gesamtbetrag in Rappen (Nenner); der Anteil selbst laeuft ueber share_probability_bps',
    ('ares-backend/services/optimizer/house_prior.py', '_probability', 'round', '572953d0b2e9784a'):
        'Eingabe-Normalisierung der Hauskalibrierung (6 Stellen), keine Anzeige',
    ('ares-backend/services/optimizer/house_prior.py', 'house_prior_sentence', 'format_spec', '014867c6fade5645'):
        'Admin-/Hauskalibrierungstext mit einer Nachkommastelle (Berater-Audit), keine Kundenanzeige',
    ('ares-backend/services/optimizer/house_prior.py', 'house_prior_sentence', 'format_spec', 'aecfa9e435a77967'):
        'Admin-/Hauskalibrierungstext mit einer Nachkommastelle (Berater-Audit), keine Kundenanzeige',
    ('ares-backend/services/optimizer/solver.py', 'build_optimizer_context', 'round', 'dfc762b5b0320f79'):
        'Steuermonate (Ganzzahl), Rechengroesse',
    ('ares-backend/services/optimizer/solver.py', '_run_resampled_solver', 'format_spec', '0f528f134be74382'):
        'Konstante Mindestquote im Diagnosetext des Resampling (Audit), keine Wahrscheinlichkeit eines Laufs',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', 'build_deterministic_projection', 'round', '6dab3d83239e0b30'):
        'Stress-Rendite in bps (Rechengroesse)',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_goal_scope_success', 'round', '3b3e15af42cf5ea7'):
        'success_rate_pct = Rechengroesse des Scores (bitgleich, H-358); angezeigt wird success_rate_bps',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '128c5d2a887d3cc9'):
        'success_rate_pct = Rechengroesse des Scores (bitgleich, H-358); angezeigt wird success_rate_bps',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'bb24644459ba3270'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '8ee074cfd8400135'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'b26e47c2773625e4'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '0258413f1172e367'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '5449090c91e5ec59'):
        'success_rate_pct = Rechengroesse des Scores (bitgleich, H-358); angezeigt wird success_rate_bps',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '8f081e190a4279de'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'b26e47c2773625e4'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '0258413f1172e367'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '5449090c91e5ec59'):
        'success_rate_pct = Rechengroesse des Scores (bitgleich, H-358); angezeigt wird success_rate_bps',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '8f081e190a4279de'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'b26e47c2773625e4'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'c4e8810e56e91ad3'):
        'Betrag x Eintrittsfaktor in Rappen (Rechengroesse)',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '796d1fa6226c92b4'):
        'Betrag x Eintrittsfaktor in Rappen (Rechengroesse)',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'c05e3148613c9708'):
        'Betrag x Eintrittsfaktor in Rappen (Rechengroesse)',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '5449090c91e5ec59'):
        'success_rate_pct = Rechengroesse des Scores (bitgleich, H-358); angezeigt wird success_rate_bps',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '76ce43160a3c75c3'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'b26e47c2773625e4'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '76ce43160a3c75c3'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', '76ce43160a3c75c3'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'b26e47c2773625e4'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'b26e47c2773625e4'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_mc_simulation.py', '_monte_carlo_goal_summary', 'round', 'b26e47c2773625e4'):
        'Deckungsgrad/Erreichungsgrad (Median) = Rechengroesse (bitgleich), keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_payload.py', '_build_goal_analysis', 'round', '32a594113724e012'):
        'funded_ratio_pct bzw. Betrag in Rappen = Rechengroesse (bitgleich); Erreichungsgrad ist Deckungsgrad, keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_payload.py', '_build_goal_analysis', 'round', '7521748b350fe30f'):
        'funded_ratio_pct bzw. Betrag in Rappen = Rechengroesse (bitgleich); Erreichungsgrad ist Deckungsgrad, keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_payload.py', '_build_goal_analysis', 'round', 'aaec3653f84c237e'):
        'funded_ratio_pct bzw. Betrag in Rappen = Rechengroesse (bitgleich); Erreichungsgrad ist Deckungsgrad, keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_payload.py', '_build_goal_analysis', 'round', 'd4174166894232aa'):
        'funded_ratio_pct bzw. Betrag in Rappen = Rechengroesse (bitgleich); Erreichungsgrad ist Deckungsgrad, keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_payload.py', '_build_goal_analysis', 'round', '7358db4b0a2e47ea'):
        'funded_ratio_pct bzw. Betrag in Rappen = Rechengroesse (bitgleich); Erreichungsgrad ist Deckungsgrad, keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_payload.py', '_build_goal_analysis', 'round', '1291ef391f248734'):
        'funded_ratio_pct bzw. Betrag in Rappen = Rechengroesse (bitgleich); Erreichungsgrad ist Deckungsgrad, keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_payload.py', '_build_goal_analysis', 'round', '6f4fd423942db355'):
        'funded_ratio_pct bzw. Betrag in Rappen = Rechengroesse (bitgleich); Erreichungsgrad ist Deckungsgrad, keine Wahrscheinlichkeit',
    ('ares-backend/services/portfolio_engine_reserve.py', '_goal_reserve_for_goal', 'round', '49954572fe1f93f9'):
        'Reservebetrag x Eintrittsfaktor in Rappen (Rechengroesse)',
    ('ares-backend/services/portfolio_engine_reserve.py', '_goal_reserve_for_goal', 'round', '49954572fe1f93f9'):
        'Reservebetrag x Eintrittsfaktor in Rappen (Rechengroesse)',
    ('ares-backend/services/portfolio_engine_reserve.py', '_compute_reserve_for_inputs', 'round', 'e8de66d4c17973db'):
        'Reservebetrag x Eintrittsfaktor in Rappen (Rechengroesse)',
    ('ares-backend/services/portfolio_engine_reserve.py', '_compute_reserve_for_inputs', 'round', 'c075bc38d1564a48'):
        'Eintrittsfaktor des bedingten Ziels als ganzzahlige Eingabe (probability_pct) im Hinweistext',
    ('ares-backend/services/portfolio_handoff.py', 'snapshot_handoff', 'round', 'e46c7ef617c9933c'):
        'Mindest-Handelsbetrag in Rappen (Rechengroesse)',
    ('ares-backend/services/wealth_cashflows.py', 'ReportWealthTaxContract.reserve_account_tax_rappen', 'round', '5e670136923c48db'):
        'Steuerbetrag in Rappen (Rechengroesse)',
    ('ares-desktop/frontend/goal-review-runtime.js', 'openGoalEditor', 'Math.round', 'edc17229c8924a90'):
        'Eingabefeld-Roundtrip (Mindest-Wkt. x100 als Ganzzahl), keine Anzeige einer Rechnung',
    ('ares-desktop/frontend/goal-review-runtime.js', 'renderGoalList', 'Math.round', 'aeae0d1fecca064c'):
        'CSS-Breite des Balkens (Ganzzahl), die sichtbare Zahl kommt aus fmtGoalSuccess (H-365 A1)',
}


def _key(hit: dict) -> tuple[str, str, str, str]:
    return (hit["file"], hit["func"], hit["kind"], hit["hash"])


def _all_hits() -> list[dict]:
    return _python_hits() + _js_hits()


def test_no_own_rounding_of_a_probability_or_share_outside_the_allowlist():
    unknown = [h for h in _all_hits() if _key(h) not in ALLOWLIST]
    assert unknown == [], "\n".join(f"{h['file']}:{h['line']} [{h['func']}] {h['kind']} {h['hash']}: {h['source']}"
                                    for h in unknown)


def test_allowlist_has_no_orphans_and_every_entry_has_a_reason():
    keys = {_key(h) for h in _all_hits()}
    orphans = [k for k in ALLOWLIST if k not in keys]
    assert orphans == [], orphans
    assert all(len(reason) >= 20 for reason in ALLOWLIST.values())


def test_scanner_finds_the_known_patterns():
    """Positivkontrollen: die Befunde von A1189c waeren rot gewesen."""
    samples = {
        "x = int(round(float(row.get('probability') or 0.0) * 100))": "round",
        "out = {'target_loss_probability_1y_pct': int(round(k / n * 100))}": "round",
        "def f(share):\n    return f'Bewertet werden {share:.0f} % des Zahlungsstroms'": "format_spec",
        "def g(p, w):\n    success_bps = round(p * w)": "round",
    }
    for src, kind in samples.items():
        scan = _PyScan("probe.py", src)
        scan.visit(ast.parse(src))
        assert [h["kind"] for h in scan.hits] == [kind], src
    negative = "def h(x):\n    duration_ms = round(x * 1000, 2)\n    weight = round(y)"
    scan = _PyScan("probe.py", negative)
    scan.visit(ast.parse(negative))
    assert scan.hits == []
    js = {  # alte Stellen aus A1189c (N-c1 Cockpit, Float-Produkt, toFixed)
        "function goalSuccessSummary(goals){\n  var weightedBps=weightTotal>0?Math.round(weightedSum/weightTotal*10000):null;\n}": "Math.round",
        "function planSolvencyHtml(plan){\n  return fmtProbPct(prob*100);\n}": "float_pct",
        "function f(){\n  return share.toFixed(1);\n}": "toFixed",
    }
    for src, kind in js.items():
        assert [h["kind"] for h in _scan_js("probe.js", src)] == [kind], src
    assert _scan_js("probe.js", "function chartW(){\n  var px=Math.round(width/2);\n}") == []
