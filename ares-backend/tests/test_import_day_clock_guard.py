"""KN6 (CI 44840465176): Waechter gegen Import-Uhren ohne feste Wanduhr.

Ein Testmodul, das auf Modulebene die Uhr liest (``TODAY = date.today()``,
``NOW = datetime.now(...)``), bindet ``tests.import_day_clock.fixed_import_clock``.
Sonst kippt der Test, wenn zwischen Import (Sammelphase) und Testlauf
Mitternacht liegt.
"""
from __future__ import annotations

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent
_MODULE_LEVEL_CLOCK = re.compile(
    r"^[A-Za-z_][A-Za-z_0-9]*[ \t]*(?::[^=\n]+)?=.*(?:\btoday\(\)|\.now\(|\butcnow\()", re.MULTILINE)


def module_level_clock_reads(source: str) -> list[str]:
    return _MODULE_LEVEL_CLOCK.findall(source)


def test_every_module_level_clock_read_is_pinned():
    offenders = []
    for path in sorted(TESTS.rglob("*.py")):
        if path.name in ("import_day_clock.py", Path(__file__).name):
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        if module_level_clock_reads(source) and "fixed_import_clock(" not in source:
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
# ``time_machine``). Die Bestandsliste lief am 01.01.2027 (CI, Wanduhr) und
# am 02.01.2027 (lokal eingefroren, 799 passed) gruen: ihre Erwartungen sind
# relativ zum Lauftag. Sie darf nur schrumpfen.

_WALL_CLOCK_READ = re.compile(r"\btoday\(\)|\.now\(|\butcnow\(")
_YEAR_AS_365_DAYS = re.compile(r"timedelta\(\s*days\s*=\s*365\b")
_CLOCK_BINDING = ("fixed_import_clock(", "time_machine")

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
    "test_optimizer_goal_liabilities.py",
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
    return bool(
        _WALL_CLOCK_READ.search(source)
        and _YEAR_AS_365_DAYS.search(source)
        and not any(marker in source for marker in _CLOCK_BINDING)
    )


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


def test_year_approximation_pattern_controls():
    # Positivkontrolle: der phase6-Fall vor zb33.
    assert year_approximation_at_wall_clock(
        "today = date.today()\nstart = today + timedelta(days=365 * 5)\n")
    assert year_approximation_at_wall_clock(
        "now = datetime.now(UTC)\nx = now + timedelta(days=365)\n")
    # Gebunden -> frei; ohne Wanduhr -> frei; 3650 ist keine Jahresnaeherung-Einheit.
    assert not year_approximation_at_wall_clock(
        "_c = fixed_import_clock(date(2026, 12, 22))\ntoday = date.today()\n"
        "x = today + timedelta(days=365 * 5)\n")
    assert not year_approximation_at_wall_clock("x = date(2026, 1, 1) + timedelta(days=365 * 5)\n")
    assert not year_approximation_at_wall_clock("today = date.today()\nx = today + timedelta(days=3650)\n")
