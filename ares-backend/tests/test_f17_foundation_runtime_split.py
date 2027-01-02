"""F17 (Codex-Entscheid Runde 3, 2026-11-07): Guard fuer die Trennung
Fachtest / Laufzeit-Sentinel des Foundation-Smoketests.

- Die Fachtests in test_stage8_foundation_smoketest.py laufen mit injizierter
  Laufzeit im normalen Shard (kein wallclock_budget-Marker). Die echte
  Wanduhr misst seit H-351 #1176 (Methodenwechsel) der gepaarte Sentinel
  scripts/wallclock/paired_sentinel.py im eigenen Job; dessen Logik,
  Kalibrierung und Ratchet prueft tests/test_paired_wallclock_sentinel.py.
- Kein Rerun verdeckt einen roten Erstlauf: weder ein flaky-Marker an diesen
  Tests noch --reruns/--last-failed in den CI-Workflows oder in addopts.
- Der serielle Job dokumentiert seine Runnerklasse (runs-on + Erfassung der
  tatsaechlichen Hardware).
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
SMOKETEST = BACKEND_ROOT / "tests" / "test_stage8_foundation_smoketest.py"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
OLD_SENTINEL = "test_foundation_wallclock_budget_sentinel"


def _decorator_names(node: ast.FunctionDef) -> list[str]:
    return [ast.unparse(d) for d in node.decorator_list]


@pytest.fixture(scope="module")
def smoketest_tests() -> dict[str, ast.FunctionDef]:
    tree = ast.parse(SMOKETEST.read_text(encoding="utf-8"))
    assert not any(
        isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "pytestmark" for t in n.targets)
        for n in tree.body
    ), "kein modulweiter Marker: Fachtests und Sentinel sind getrennt markiert"
    return {
        n.name: n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
    }


def test_fachtests_carry_no_wallclock_marker_and_old_sentinel_is_replaced(smoketest_tests):
    # H-351 #1176: der klassenblinde 15000-ms-Sentinel ist durch den gepaarten
    # Sentinel (eigener CI-Job) ersetzt, nicht angehoben.
    assert OLD_SENTINEL not in smoketest_tests
    for name, node in smoketest_tests.items():
        assert not any("wallclock_budget" in d for d in _decorator_names(node)), name
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert "scripts/wallclock/paired_sentinel.py" in workflow


def test_fachtest_uses_injected_runtime(smoketest_tests):
    source = ast.unparse(smoketest_tests["test_foundation_case_yields_green_or_yellow_verdict"])
    assert "INJECTED_ELAPSED_MS" in source


def test_no_flaky_marker_on_foundation_tests(smoketest_tests):
    for name, node in smoketest_tests.items():
        assert not any("flaky" in d for d in _decorator_names(node)), name


_RERUN = re.compile(r"--reruns\b|--last-failed\b|--lf\b|--failed-first\b|--ff\b|--sw\b|--stepwise\b")


def _run_blocks(node):
    """Alle ``run:``-Bloecke eines Workflows (auch verschachtelt)."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "run" and isinstance(value, str):
                yield value
            else:
                yield from _run_blocks(value)
    elif isinstance(node, list):
        for item in node:
            yield from _run_blocks(item)


def _rerun_findings(run: str) -> list[str]:
    """N-880-06: den ganzen run-Block pruefen (Fortsetzungszeilen mit
    Backslash, Zeilen, die mit -o/-m beginnen), nicht nur Zeilen mit
    'pytest'. Bloecke ohne pytest-Aufruf sind ausgenommen (z.B. git pull
    --ff-only)."""
    if "pytest" not in run:
        return []
    return [m.group(0) for m in _RERUN.finditer(run)]


@pytest.mark.parametrize("workflow", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_ci_workflows_do_not_rerun_pytest(workflow):
    import yaml

    data = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    for run in _run_blocks(data):
        assert not _rerun_findings(run), f"{workflow.name}: {run.strip()[:200]}"


_MULTILINE_RUNS = [
    "python -m pytest tests/ \\\n  -o junit_family=xunit1 --reruns 2",
    "python -m pytest tests/ \\\n  -m wallclock_budget \\\n  --lf",
    "pytest -q \\\n-o addopts=--reruns=1",
]


@pytest.mark.parametrize("run", _MULTILINE_RUNS)
def test_rerun_guard_catches_multiline_commands(run):
    # Fortsetzungszeilen beginnen mit -o/-m bzw. Leerzeichen, nicht mit "--"
    # und enthalten kein "pytest" -- die alte Zeilenpruefung liess sie durch.
    assert "\n" in run
    assert _rerun_findings(run)


def test_pytest_addopts_do_not_rerun():
    pyproject = (BACKEND_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    addopts = re.search(r'^addopts\s*=\s*"([^"]*)"', pyproject, re.M)
    assert addopts is not None
    assert not _RERUN.search(addopts.group(1))


def test_wallclock_job_documents_runner_class():
    import yaml

    workflow = yaml.safe_load((WORKFLOWS / "test.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["backend-test-wallclock"]
    assert job["runs-on"] == "ubuntu-latest"
    step = next(s for s in job["steps"] if s.get("name") == "Record runner class")
    assert "nproc --all" in step["run"] and "GITHUB_STEP_SUMMARY" in step["run"]
    # Der gepaarte Sentinel haelt Runnerklasse, Quotienten und Messwerte im
    # JSON-Beleg und in der Job-Zusammenfassung fest.
    sentinel = workflow["jobs"]["backend-foundation-sentinel"]
    assert sentinel["runs-on"] == "ubuntu-latest"
    report = next(s for s in sentinel["steps"] if s.get("name") == "Report paired measurement")
    assert report.get("if") == "always()"
    assert "class_id" in report["run"] and "ratios" in report["run"] and "GITHUB_STEP_SUMMARY" in report["run"]
