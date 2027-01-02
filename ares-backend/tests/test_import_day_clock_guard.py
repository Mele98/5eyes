"""KN6 (CI 44840465176): Waechter gegen Import-Uhren ohne feste Wanduhr.

Ein Testmodul, das auf Modulebene die Uhr liest (``TODAY = date.today()``,
``NOW = datetime.now(...)``), bindet ``tests.import_day_clock.fixed_import_clock``.
Sonst kippt der Test, wenn zwischen Import (Sammelphase) und Testlauf
Mitternacht liegt.
"""
from __future__ import annotations

import ast
import re
import warnings
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
_MODULE_LEVEL_CLOCK = re.compile(
    r"^[A-Za-z_][A-Za-z_0-9]*[ \t]*(?::[^=\n]+)?=.*(?:\btoday\(\)|\.now\(|\butcnow\()", re.MULTILINE)


def module_level_clock_reads(source: str) -> list[str]:
    return _MODULE_LEVEL_CLOCK.findall(source)


# --------------------------------------------------------------------------
# C-H385-03 (Codex H-385 §3): Syntaxbaum statt Freitext. Eine Uhrbindung
# zaehlt nur, wenn sie tatsaechlich wirkt -- ein Kommentar, ein String oder
# ein blosser Import von ``time_machine`` bindet nichts.

_CLOCK_ATTRS = frozenset({"today", "now", "utcnow"})


def _is_clock_read(node) -> bool:
    """``x.today()``, ``x.now(...)``, ``x.utcnow()`` als echter Aufruf."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _CLOCK_ATTRS


def _is_365_multiple(node) -> bool:
    """365 oder ein Produkt mit dem Faktor 365, in beiden Richtungen (365*5, 5*365,
    365*n), auch mit Zu- oder Abschlag (365*5 + 1)."""
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value == 365
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        return _is_365_multiple(node.left) or _is_365_multiple(node.right)
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult) and (
        _is_365_multiple(node.left) or _is_365_multiple(node.right))


def _is_year_as_365_days(node) -> bool:
    """``timedelta(days=365*N)`` bzw. ``timedelta(365*N)`` (Positionsargument = Tage)."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if not ((isinstance(func, ast.Name) and func.id == "timedelta")
            or (isinstance(func, ast.Attribute) and func.attr == "timedelta")):
        return False
    days = [kw.value for kw in node.keywords if kw.arg == "days"] + node.args[:1]
    return any(_is_365_multiple(value) for value in days)


def _is_travel(node) -> bool:
    """``time_machine.travel(...)`` (auch ``.start()`` darauf)."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "start":
        return _is_travel(func.value)
    return (isinstance(func, ast.Attribute) and func.attr == "travel"
            and isinstance(func.value, ast.Name) and func.value.id == "time_machine")


def _is_fixed_import_clock(node) -> bool:
    func = getattr(node, "func", None)
    return isinstance(node, ast.Call) and (
        (isinstance(func, ast.Name) and func.id == "fixed_import_clock")
        or (isinstance(func, ast.Attribute) and func.attr == "fixed_import_clock"))


def _is_autouse_fixture(fn) -> bool:
    for deco in fn.decorator_list:
        if isinstance(deco, ast.Call) and any(
                kw.arg == "autouse" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                for kw in deco.keywords):
            return True
    return False


def _module_clock_bound(tree: ast.Module) -> bool:
    """Wirksam fuer das ganze Modul: ``NAME = fixed_import_clock(...)`` auf
    Modulebene (autouse-Fixture, von pytest nur als Modulattribut gesammelt),
    ``time_machine.travel(...).start()`` auf Modulebene oder eine autouse-Fixture
    des Moduls, die ``with time_machine.travel(...)`` betritt."""
    for stmt in tree.body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _is_fixed_import_clock(stmt.value):
            return True
        if isinstance(stmt, ast.Expr) and _is_travel(stmt.value) and isinstance(stmt.value.func, ast.Attribute) \
                and stmt.value.func.attr == "start":
            return True
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_autouse_fixture(stmt):
            if any(isinstance(n, (ast.With, ast.AsyncWith)) and any(_is_travel(i.context_expr) for i in n.items)
                   for n in ast.walk(stmt)):
                return True
    return False


def _locally_bound_nodes(tree: ast.Module) -> set[int]:
    """Knoten unter einer wirksamen lokalen Uhr: ``with time_machine.travel``,
    ``@time_machine.travel`` (Funktion/Klasse) oder die pytest-Fixture
    ``time_machine`` mit ``time_machine.move_to(...)`` in derselben Funktion."""
    bound: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)) and any(_is_travel(i.context_expr) for i in node.items):
            for stmt in node.body:
                bound.update(id(n) for n in ast.walk(stmt))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if any(_is_travel(d) for d in node.decorator_list):
                bound.update(id(n) for n in ast.walk(node))
            elif not isinstance(node, ast.ClassDef) and "time_machine" in {a.arg for a in node.args.args} and any(
                    isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "move_to"
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "time_machine"
                    for n in ast.walk(node)):
                bound.update(id(n) for n in ast.walk(node))
    return bound


def _parse(source: str):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)  # ungueltige Escapes in fremden Testmodulen
        try:
            return ast.parse(source)
        except SyntaxError:
            return None


def module_clock_bound(source: str) -> bool:
    tree = _parse(source)
    return tree is not None and _module_clock_bound(tree)


def test_every_module_level_clock_read_is_pinned():
    offenders = []
    for path in sorted(TESTS.rglob("*.py")):
        if path.name in ("import_day_clock.py", Path(__file__).name):
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        if module_level_clock_reads(source) and not module_clock_bound(source):
            offenders.append(str(path.relative_to(TESTS)))
    assert not offenders, offenders


def test_guard_pattern_controls():
    assert module_level_clock_reads("TODAY = date.today()\n")
    assert module_level_clock_reads("NOW = datetime.now(timezone.utc).isoformat()\n")
    assert module_level_clock_reads("_X = (date.today() + timedelta(days=3)).isoformat()\n")
    assert not module_level_clock_reads("    today = date.today()\n")
    assert not module_level_clock_reads("def f():\n    return datetime.now()\n")
    # Fehlalarm aus einem Docstring (Doppelpunkt ... Gleichheitszeichen ueber Zeilen).
    assert not module_level_clock_reads('Teil B: Kurse\nliefern = x\nNOW wird mit .now( gelesen\n')
    # C-H385-03: Bindung nur, wenn wirksam.
    assert module_clock_bound("_c = fixed_import_clock(TODAY)\n")
    assert not module_clock_bound("# _c = fixed_import_clock(TODAY)\n")
    assert not module_clock_bound("NOTE = 'fixed_import_clock(TODAY)'\n")
    assert not module_clock_bound("fixed_import_clock(TODAY)\n")  # nicht als Modulattribut -> nie gesammelt
    assert not module_clock_bound("def f():\n    _c = fixed_import_clock(TODAY)\n")


# --------------------------------------------------------------------------
# zb33 (Zeitbombe 01.01.2027): Jahresnaeherung an der Wanduhr.
#
# ``test_optimizer_phase6`` legte Zieldaten als ``date.today() + timedelta(
# days=365 * N)`` an und pinnte Kalenderjahr-Zaehlungen (Buckets, Horizont).
# In den ersten Januartagen fallen solche Daten wegen der Schalttage ins
# Vorjahr (01.01.2027 + 1825 T. = 31.12.2031); die Zaehlung kippt, obwohl das
# Produkt korrekt rechnet. Der Modulebene-Waechter oben sieht das nicht, weil
# die Uhr erst zur Laufzeit gelesen wird.
#
# Ratchet: Ein Modul, das die Wanduhr liest UND ein Jahr als 365 Tage
# annaehert, bindet eine feste Uhr (``fixed_import_clock`` oder
# ``time_machine``), jeweils ausserhalb einer wirksamen Bindung gezaehlt
# (C-H385-03: Syntaxbaum). Die Bestandsliste lief am 01.01.2027 (CI, Wanduhr)
# und am 02.01.2027 (lokal eingefroren, 799 passed) gruen: ihre Erwartungen
# sind relativ zum Lauftag. Sie darf nur schrumpfen.
# C-H385-03: test_optimizer_goal_liabilities.py gestrichen -- der Freitext
# fand nur ``date.today()`` in einem Kommentar; das Modul rechnet ab AS_OF.

_YEAR_APPROX_UNBOUND_BASELINE = frozenset({
    "test_de_onboarding_integration.py",
    "test_elig_override_followups.py",
    "test_engine_de_jurisdiction_wiring.py",
    "test_goal_achievability_evaluation_scope.py",
    "test_goal_liability_target_year_index_never_wraps.py",
    "test_importance_sampling_ess.py",
    "test_manual_target_bps_ignored_by_stochastic_solver.py",
    "test_maximize_goal_and_hardness.py",
    "test_objective_domain_non_finite_guards.py",
    "test_optimizer_context.py",
    "test_optimizer_goal_weighting_mode_not_bound_to_hash.py",
    "test_optimizer_integration.py",
    "test_optimizer_is_auto_activation.py",
    "test_optimizer_runs.py",
    "test_optimizer_shadow_mode.py",
    "test_optimizer_solver.py",
    "test_pension_availability_unlocked_reserve.py",
    "test_r00d_goal_shortfall_snapshot.py",
    "test_rec001_cross_tenant_product_visibility.py",
    "test_restriktionen_tilts_audit_fixes.py",
    "test_sprint_b_batch2.py",
    "test_sprint_b_batch3.py",
    "test_sprint_b_batch4.py",
    "test_sprint_b_batch5.py",
})


def year_approximation_at_wall_clock(source: str) -> bool:
    """Wanduhr-Lesung UND Jahr als 365 Tage, beide ausserhalb einer wirksamen
    Uhrbindung (Syntaxbaum; Kommentare und Strings zaehlen nicht)."""
    tree = _parse(source)
    if tree is None or _module_clock_bound(tree):
        return False
    bound = _locally_bound_nodes(tree)
    nodes = [n for n in ast.walk(tree) if id(n) not in bound]
    return any(_is_clock_read(n) for n in nodes) and any(_is_year_as_365_days(n) for n in nodes)


def _year_approximation_offenders() -> set[str]:
    found = set()
    for path in sorted(TESTS.rglob("*.py")):
        if path.name in ("import_day_clock.py", Path(__file__).name):
            continue
        if year_approximation_at_wall_clock(path.read_text(encoding="utf-8", errors="replace")):
            found.add(str(path.relative_to(TESTS)).replace("\\", "/"))
    return found


def test_no_new_year_approximation_at_wall_clock():
    new = sorted(_year_approximation_offenders() - _YEAR_APPROX_UNBOUND_BASELINE)
    assert not new, (
        "today()/now() + timedelta(days=365*N) ohne feste Uhr kippt in den ersten "
        f"Januartagen (Schalttage); fixed_import_clock binden: {new}"
    )


def test_year_approximation_baseline_only_shrinks():
    stale = sorted(_YEAR_APPROX_UNBOUND_BASELINE - _year_approximation_offenders())
    assert not stale, f"gebunden oder entfernt -- aus der Bestandsliste streichen: {stale}"


def test_every_test_module_parses():
    """Ein Modul, das der Syntaxbaum nicht lesen kann, waere fuer beide Waechter unsichtbar."""
    bad = [str(p.relative_to(TESTS)) for p in sorted(TESTS.rglob("*.py"))
           if _parse(p.read_text(encoding="utf-8", errors="replace")) is None]
    assert bad == []


_TODAY = "from datetime import date, timedelta\ntoday = date.today()\n"


@pytest.mark.parametrize("source, expected", [
    # Positivkontrolle: der phase6-Fall vor zb33.
    (_TODAY + "start = today + timedelta(days=365 * 5)\n", True),
    ("now = datetime.now(UTC)\nx = now + timedelta(days=365)\n", True),
    # C-H385-03 Codex-Reproduktionen: Multiplikation in beiden Richtungen, Positionsargument.
    (_TODAY + "x = today + timedelta(days=5 * 365)\n", True),
    (_TODAY + "x = today + timedelta(365 * 5)\n", True),
    (_TODAY + "x = today + timedelta(5 * 365, hours=1)\n", True),
    (_TODAY + "x = today + datetime.timedelta(days=n * 365)\n", True),
    (_TODAY + "x = today + timedelta(days=(365 * 5))\n", True),
    # Kommentar, String oder blosser Import binden nicht.
    (_TODAY + "# time_machine\nx = today + timedelta(days=365 * 5)\n", True),
    (_TODAY + "import time_machine\nx = today + timedelta(days=365 * 5)\n", True),
    (_TODAY + "NOTE = 'fixed_import_clock(date(2026, 1, 1))'\nx = today + timedelta(days=365 * 5)\n", True),
    (_TODAY + "def f():\n    _c = fixed_import_clock(date(2026, 12, 22))\nx = today + timedelta(days=365 * 5)\n", True),
    # Wirksam gebunden -> frei.
    ("_c = fixed_import_clock(date(2026, 12, 22))\n" + _TODAY + "x = today + timedelta(days=365 * 5)\n", False),
    ("import time_machine\n@time_machine.travel('2026-06-01')\ndef test_a():\n"
     "    x = date.today() + timedelta(days=5 * 365)\n", False),
    ("import time_machine\ndef test_a():\n    with time_machine.travel('2026-06-01'):\n"
     "        x = date.today() + timedelta(365 * 5)\n", False),
    ("def test_a(time_machine):\n    time_machine.move_to('2026-06-01')\n"
     "    x = date.today() + timedelta(days=365 * 5)\n", False),
    ("import pytest, time_machine\n@pytest.fixture(autouse=True)\ndef _clock():\n"
     "    with time_machine.travel('2026-06-01'):\n        yield\n"
     "def test_a():\n    x = date.today() + timedelta(days=365 * 5)\n", False),
    (_TODAY + "x = today + timedelta(days=365 * 5 + 1)\n", True),
    # Fixture mit Uhr, aber nicht autouse: bindet nur, wer sie anfordert -> Modul nicht gebunden.
    ("import pytest, time_machine\n@pytest.fixture\ndef _clock():\n"
     "    with time_machine.travel('2026-06-01'):\n        yield\n"
     "def test_a():\n    x = date.today() + timedelta(days=365 * 5)\n", True),
    # Nur teilweise gebunden: die Lesung ausserhalb zaehlt.
    ("import time_machine\ndef test_a():\n    with time_machine.travel('2026-06-01'):\n        pass\n"
     "    x = date.today() + timedelta(days=365 * 5)\n", True),
    ("def test_a(time_machine):\n    x = date.today() + timedelta(days=365 * 5)\n", True),  # Fixture ohne move_to
    # Ohne Wanduhr bzw. ohne Jahresnaeherung -> frei; 3650 ist keine Jahresnaeherung-Einheit.
    ("x = date(2026, 1, 1) + timedelta(days=365 * 5)\n", False),
    (_TODAY + "x = today + timedelta(days=3650)\n", False),
    (_TODAY + "x = today + timedelta(days=366 * 5)\n", False),
    (_TODAY + "x = today + timedelta(weeks=365)\n", False),
    ("x = date(2026, 1, 1)  # date.today() + timedelta(days=365 * 5)\n", False),
])
def test_year_approximation_pattern_controls(source, expected):
    assert year_approximation_at_wall_clock(source) is expected
