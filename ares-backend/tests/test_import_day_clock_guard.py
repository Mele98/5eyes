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


# A1200b F1215-1: Jahresnaeherung auch ueber Konstanten, Literale, Wochen,
# Stunden, Aliase und Float-Faktoren. Eine Faltung rechnet einfache
# Zuweisungen von Modul- und Funktionsebene aus (Name -> Zahl); ein Ausdruck
# ist verdaechtig, wenn er einen Jahresfaktor enthaelt (365, 366, 365.25,
# 365.2425; bei Wochen 52) oder zu einem positiven Vielfachen davon faltet
# (1825, 3650, 730 ...).
_YEAR_DAY_FACTORS = (365, 366, 365.25, 365.2425)
_UNIT_DAYS = {"days": 1, "weeks": 7, "hours": 1 / 24, "minutes": 1 / 1440, "seconds": 1 / 86400,
              "milliseconds": 1 / 86_400_000, "microseconds": 1 / 86_400_000_000}
_TIMEDELTA_NAMES = frozenset({"timedelta", "Timedelta"})


class _Scope:
    """Namen -> Ausdruck (einfache Zuweisungen im ganzen Modul) und Aliase von timedelta."""

    def __init__(self, tree):
        self.values: dict[str, list] = {}
        self.timedelta_names = set(_TIMEDELTA_NAMES)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name):
                        self.values.setdefault(t.id, []).append(node.value)
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in _TIMEDELTA_NAMES:
                        self.timedelta_names.add(alias.asname or alias.name)
        for _ in range(3):  # td = timedelta
            for name, vals in self.values.items():
                if any(isinstance(v, (ast.Name, ast.Attribute)) and self.is_timedelta_ref(v) for v in vals):
                    self.timedelta_names.add(name)

    def is_timedelta_ref(self, func) -> bool:
        return (isinstance(func, ast.Name) and func.id in self.timedelta_names) or (
            isinstance(func, ast.Attribute) and func.attr in _TIMEDELTA_NAMES)

    def fold(self, node, depth=0):
        """Zahlwert eines Ausdrucks oder None (nicht statisch bestimmbar)."""
        if depth > 12:
            return None
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.Name):
            vals = self.values.get(node.id, [])
            got = {self.fold(v, depth + 1) for v in vals}
            return got.pop() if len(got) == 1 else None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            v = self.fold(node.operand, depth + 1)
            return None if v is None else (-v if isinstance(node.op, ast.USub) else v)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("int", "round", "float") \
                and len(node.args) == 1:
            v = self.fold(node.args[0], depth + 1)
            return None if v is None else {"int": int, "round": round, "float": float}[node.func.id](v)
        if isinstance(node, ast.BinOp):
            left, right = self.fold(node.left, depth + 1), self.fold(node.right, depth + 1)
            if left is None or right is None:
                return None
            try:
                return {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
                        ast.FloorDiv: lambda a, b: a // b, ast.Div: lambda a, b: a / b}[type(node.op)](left, right)
            except (KeyError, ZeroDivisionError):
                return None
        return None

    def has_factor(self, node, factors, depth=0) -> bool:
        """Enthaelt der Ausdruck einen Jahresfaktor (direkt oder ueber einen Namen)?"""
        if depth > 12:
            return False
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value in factors
        if isinstance(node, ast.Name):
            return any(self.has_factor(v, factors, depth + 1) for v in self.values.get(node.id, []))
        return any(self.has_factor(c, factors, depth + 1) for c in ast.iter_child_nodes(node)
                   if isinstance(c, ast.expr))


def _year_multiple(days) -> bool:
    if days is None or not days > 0:
        return False
    return any(abs(days / f - round(days / f)) < 1e-9 and round(days / f) >= 1 for f in _YEAR_DAY_FACTORS) \
        or any(int(f * n) == days for f in (365.25, 365.2425) for n in range(1, 101))


def _delta_is_year_like(unit: str, value, scope: _Scope) -> bool:
    if unit == "weeks":
        w = scope.fold(value)
        return scope.has_factor(value, (52,)) or (w is not None and w > 0 and w % 52 == 0)
    if unit not in _UNIT_DAYS:
        return False
    if scope.has_factor(value, _YEAR_DAY_FACTORS):
        return True
    v = scope.fold(value)
    return v is not None and _year_multiple(v * _UNIT_DAYS[unit])


def _is_year_as_365_days(node, scope: _Scope | None = None) -> bool:
    """``timedelta(days=365*N)``, ``timedelta(365*N)`` (Position = Tage), auch
    ``weeks=52*N``, ``hours=24*365*N``, ``**{'days': ...}``, Aliase
    (``timedelta as td``, ``td = timedelta``), ``pd.Timedelta``,
    ``np.timedelta64(N, 'D')``, Literale (1825, 3650), Namen (``Y = 365``)."""
    if not isinstance(node, ast.Call):
        return False
    scope = scope or _Scope(ast.Module(body=[], type_ignores=[]))
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "timedelta64":
        unit = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else "D"
        units = {"D": "days", "W": "weeks", "h": "hours", "m": "minutes", "s": "seconds"}
        return bool(node.args) and _delta_is_year_like(units.get(unit, ""), node.args[0], scope)
    if not scope.is_timedelta_ref(func):
        return False
    pairs = [("days", node.args[0])] if node.args else []
    for kw in node.keywords:
        if kw.arg is not None:
            pairs.append((kw.arg, kw.value))
        else:  # **{...} bzw. **name mit Dict-Zuweisung
            dicts = [kw.value] if isinstance(kw.value, ast.Dict) else (
                scope.values.get(kw.value.id, []) if isinstance(kw.value, ast.Name) else [])
            for d in dicts:
                if isinstance(d, ast.Dict):
                    pairs += [(k.value, v) for k, v in zip(d.keys, d.values)
                              if isinstance(k, ast.Constant) and isinstance(k.value, str)]
    return any(_delta_is_year_like(unit, value, scope) for unit, value in pairs)


def _is_ordinal_year_shift(node, scope: _Scope) -> bool:
    """``d.toordinal() + 365*N`` bzw. ``time.time() + 365*N*86400``."""
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub))):
        return False
    for call, other in ((node.left, node.right), (node.right, node.left)):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
            if call.func.attr == "toordinal" and _delta_is_year_like("days", other, scope):
                return True
            if call.func.attr == "time" and _delta_is_year_like("seconds", other, scope):
                return True
    return False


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


def _is_stop(stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(
        stmt.value.func, ast.Attribute) and stmt.value.func.attr == "stop"


def _module_clock_bound(tree: ast.Module) -> bool:
    """Wirksam fuer das ganze Modul: ``NAME = fixed_import_clock(...)`` auf
    Modulebene (autouse-Fixture, von pytest nur als Modulattribut gesammelt),
    ``time_machine.travel(...).start()`` auf Modulebene ohne folgendes
    ``.stop()`` oder eine autouse-Fixture des Moduls, die ``with
    time_machine.travel(...)`` direkt in ihrem Koerper betritt (A1200b: nicht
    unter ``if``/``try``/Schleife -- toter Code bindet nichts)."""
    for index, stmt in enumerate(tree.body):
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _is_fixed_import_clock(stmt.value):
            return True
        if isinstance(stmt, ast.Expr) and _is_travel(stmt.value) and isinstance(stmt.value.func, ast.Attribute) \
                and stmt.value.func.attr == "start":
            if not any(_is_stop(later) for later in tree.body[index + 1:]):
                return True
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_autouse_fixture(stmt):
            if any(isinstance(n, (ast.With, ast.AsyncWith)) and any(_is_travel(i.context_expr) for i in n.items)
                   for n in stmt.body):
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
                    isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                    and isinstance(n.value.func, ast.Attribute) and n.value.func.attr == "move_to"
                    and isinstance(n.value.func.value, ast.Name) and n.value.func.value.id == "time_machine"
                    for n in node.body):  # A1200b: nur direkt im Funktionskoerper, nie unter if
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
    # A1200b F1215-1 (Erkennung erweitert um time.time() + 365*86400): nur das
    # Dateialter (mtime) eines Dummy-Backups, keine Kalenderrechnung und keine
    # Jahresgrenze im Ergebnis (retain_days=0 loescht nie) -- begruendete Aufnahme.
    "test_backup.py",
})


def year_approximation_at_wall_clock(source: str) -> bool:
    """Wanduhr-Lesung UND Jahr als 365 Tage, beide ausserhalb einer wirksamen
    Uhrbindung (Syntaxbaum; Kommentare und Strings zaehlen nicht)."""
    tree = _parse(source)
    if tree is None or _module_clock_bound(tree):
        return False
    bound = _locally_bound_nodes(tree)
    scope = _Scope(tree)
    nodes = [n for n in ast.walk(tree) if id(n) not in bound]
    clock = any(_is_clock_read(n) or (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                      and n.func.attr == "time" and isinstance(n.func.value, ast.Name)
                                      and n.func.value.id == "time") for n in nodes)
    return clock and any(_is_year_as_365_days(n, scope) or _is_ordinal_year_shift(n, scope) for n in nodes)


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
    # A1200b F1215-1: Vielfache und Umwege sind ebenfalls Jahresnaeherungen
    # (der fruehere Kontrollfall «3650 frei» war falsch: 3650 = 10 x 365).
    (_TODAY + "x = today + timedelta(days=3650)\n", True),
    (_TODAY + "x = today + timedelta(days=1825)\n", True),
    (_TODAY + "x = today + timedelta(days=730)\n", True),
    (_TODAY + "x = today + timedelta(days=366 * 5)\n", True),
    (_TODAY + "x = today + timedelta(weeks=52 * 5)\n", True),
    (_TODAY + "x = today + timedelta(weeks=260)\n", True),
    (_TODAY + "x = today + timedelta(hours=24 * 365 * 5)\n", True),
    (_TODAY + "x = today + timedelta(days=int(365.25 * 5))\n", True),
    (_TODAY + "x = today + timedelta(days=365.2425 * years)\n", True),
    (_TODAY + "Y = 365\nx = today + timedelta(days=Y * 5)\n", True),
    (_TODAY + "def f():\n    y = 366\n    n = y * 2\n    return today + timedelta(days=n)\n", True),
    (_TODAY + "SPAN = 5 * 365 + 1\nx = today + timedelta(days=SPAN)\n", True),
    (_TODAY + "SPAN = 1825\nx = today + timedelta(days=SPAN)\n", True),  # nur ueber die Faltung des Namens
    (_TODAY + "N = 5\nx = today + timedelta(days=N * 73 * 5)\n", True),
    ("from datetime import date, timedelta as td\nx = date.today() + td(days=365 * 5)\n", True),
    ("from datetime import date, timedelta\nD = timedelta\nx = date.today() + D(days=1825)\n", True),
    (_TODAY + "kw = {'days': 365 * 5}\nx = today + timedelta(**kw)\n", True),
    (_TODAY + "x = today + timedelta(**{'weeks': 52})\n", True),
    ("import pandas as pd\nx = pd.Timestamp.today() + pd.Timedelta(days=365 * 5)\n", True),
    ("import numpy as np\nfrom datetime import date\nx = np.datetime64(date.today()) + np.timedelta64(1825, 'D')\n", True),
    ("from datetime import date\nx = date.fromordinal(date.today().toordinal() + 365 * 5)\n", True),
    ("import time\nx = time.time() + 365 * 5 * 86400\n", True),
    ("from datetime import date as d, timedelta\nx = d.today() + timedelta(days=365 * 5)\n", True),
    # A1200b: Bindung in totem Code bzw. gestoppt bindet nicht.
    ("import pytest, time_machine\nfrom datetime import date, timedelta\n@pytest.fixture(autouse=True)\ndef _c():\n"
     "    if False:\n        with time_machine.travel('2026-06-01'):\n            pass\n    yield\n"
     "def test_a():\n    x = date.today() + timedelta(days=365 * 5)\n", True),
    ("from datetime import date, timedelta\ndef test_a(time_machine):\n    if False:\n"
     "        time_machine.move_to('2026-06-01')\n    x = date.today() + timedelta(days=365 * 5)\n", True),
    ("import time_machine\nfrom datetime import date, timedelta\ntime_machine.travel('2026-06-01').start()\n"
     "time_machine.travel('2026-06-01').stop()\ndef test_a():\n    x = date.today() + timedelta(days=365 * 5)\n", True),
    ("from datetime import date, timedelta\nif False:\n    _c = fixed_import_clock(date(2026, 1, 1))\n"
     "x = date.today() + timedelta(days=365 * 5)\n", True),
    # Gegenkontrollen: wirksam gestartet (ohne stop) bindet; Kalenderarithmetik und Nicht-Vielfache frei.
    ("import time_machine\nfrom datetime import date, timedelta\ntime_machine.travel('2026-06-01').start()\n"
     "def test_a():\n    x = date.today() + timedelta(days=365 * 5)\n", False),
    ("from dateutil.relativedelta import relativedelta\nfrom datetime import date\nx = date.today() + relativedelta(years=5)\n", False),
    ("x = date(2026, 1, 1) + timedelta(days=365 * 5)\n", False),
    (_TODAY + "x = today + timedelta(days=3651)\n", False),
    (_TODAY + "x = today + timedelta(days=30)\n", False),
    (_TODAY + "x = today + timedelta(days=0)\n", False),
    (_TODAY + "x = today + timedelta(weeks=365)\n", False),
    (_TODAY + "x = today + timedelta(weeks=51)\n", False),
    (_TODAY + "x = today + timedelta(hours=24)\n", False),
    ("import pandas as pd\nx = pd.Timestamp.today() + pd.Timedelta(nanoseconds=365 * 5)\n", False),  # keine Tageseinheit
    ("x = date(2026, 1, 1)  # date.today() + timedelta(days=365 * 5)\n", False),
])
def test_year_approximation_pattern_controls(source, expected):
    assert year_approximation_at_wall_clock(source) is expected
