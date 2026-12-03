"""H-217 C-G1-04/-05/-06 (Paket SG1-B): Lieferkettenvertrag als Regressionstest.

- jede Action auf einen 40-Hex-Commit gepinnt (mit lesbarem Versionskommentar);
- jedes Checkout ohne gespeicherte Zugangsdaten; jeder Workflow mit expliziten
  Minimalrechten;
- Laufzeitabhaengigkeiten exakt gepinnt (keine Bereiche);
- Schwachstellen-Gate fail-closed (Scannerfehler, Fund ohne Ausnahme,
  abgelaufene/unvollstaendige Ausnahme sind rot);
- Governance-Dateien vorhanden.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
spec = importlib.util.spec_from_file_location("dependency_audit_gate", ROOT / "scripts" / "dependency_audit_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def _steps():
    for path in WORKFLOWS:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job in data["jobs"].values():
            for step in job.get("steps", []):
                yield path.name, step


def test_every_action_is_pinned_to_a_full_commit_with_version_comment():
    for path in WORKFLOWS:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.search(r"\buses:\s*(\S+)", line)
            if match:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", match.group(1)), (path.name, line)
                assert re.search(r"#\s*v\d+", line), f"Versionskommentar fehlt: {path.name}: {line}"


def test_every_checkout_drops_credentials_and_every_workflow_is_read_only():
    checkouts = [(name, step) for name, step in _steps() if str(step.get("uses", "")).startswith("actions/checkout@")]
    assert checkouts
    for name, step in checkouts:
        assert (step.get("with") or {}).get("persist-credentials") is False, name
    for path in WORKFLOWS:
        assert yaml.safe_load(path.read_text(encoding="utf-8")).get("permissions") == {"contents": "read"}, path.name


def test_runtime_requirements_are_exact():
    for name in ("requirements.txt", "requirements-dev.txt"):
        for line in (ROOT / "ares-backend" / name).read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line and line != "-r requirements.txt":
                assert "==" in line and not re.search(r"(>=|<=|~=|!=|>|<)", line.replace("==", "")), (name, line)


TEST_TOOLS = ("pytest", "pytest-cov", "pytest-rerunfailures", "pytest-xdist", "pytest-split", "execnet",
              "pypdf", "time-machine", "httpx", "hypothesis", "mutmut", "playwright")


def _names(text: str) -> set[str]:
    return {re.split(r"[=\[<>~!]", line.split("#", 1)[0].strip(), 1)[0].lower()
            for line in text.splitlines() if line.split("#", 1)[0].strip() and not line.startswith("-")}


def test_c_g1_13_runtime_requirements_contain_no_test_tools():
    """H-217 C-G1-13: Laufzeit (EXE/SBOM) und Testwerkzeuge getrennt."""
    runtime = _names((ROOT / "ares-backend" / "requirements.txt").read_text(encoding="utf-8"))
    dev_text = (ROOT / "ares-backend" / "requirements-dev.txt").read_text(encoding="utf-8")
    assert not runtime & set(TEST_TOOLS), runtime & set(TEST_TOOLS)
    assert [l for l in dev_text.splitlines() if l and not l.startswith("#")][0] == "-r requirements.txt"
    assert {"pytest", "httpx", "pypdf"} <= _names(dev_text)
    workflows = {p.name: p.read_text(encoding="utf-8") for p in WORKFLOWS}
    assert "pip install -r requirements.txt" not in workflows["test.yml"]
    assert "pip-audit -r ares-backend/requirements-dev.txt" in workflows["dependency_audit.yml"]
    pack = workflows["packaging_smoke.yml"]
    # H-222: die Startstatus-Probe (mit Testwerkzeugen) laeuft erst NACH dem Build;
    # PyInstaller baut nur in der hashgebundenen Release-Umgebung.
    assert pack.index("pip install -r requirements-dev.txt") > pack.index("run: npm run pack")


def test_dependency_audit_never_swallows_findings_and_pins_the_auditor():
    text = (ROOT / ".github" / "workflows" / "dependency_audit.yml").read_text(encoding="utf-8")
    assert "continue-on-error" not in text and "|| true" not in text
    assert re.search(r"pip install pip-audit==\d+\.\d+\.\d+", text)
    assert "scripts/dependency_audit_gate.py" in text


def test_governance_files_exist():
    for rel in (".github/dependabot.yml", ".github/CODEOWNERS", "SECURITY.md"):
        assert (ROOT / rel).is_file(), rel
    owners = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    for path in ("/.github/", "/ares-backend/services/auth.py", "/ares-backend/config.py", "/ares-desktop/main.js"):
        assert path in owners


def test_registered_exceptions_are_complete():
    entries = json.loads((ROOT / ".github" / "dependency-exceptions.json").read_text(encoding="utf-8"))
    for entry in entries:
        assert all(str(entry.get(key) or "").strip() for key in gate.REQUIRED), entry
        dt.date.fromisoformat(entry["expires"])


# ------------------------------------------------------------------ Gate

TODAY = dt.date(2026, 12, 3)
EXC = {"directory": "app", "package": "lib", "reason": "r", "exposure": "e", "compensation": "c",
       "owner": "o", "expires": "2026-12-17", "upgrade_path": "u"}


def _report(**vulns):
    return {"vulnerabilities": {name: {"severity": sev} for name, sev in vulns.items()}, "metadata": {"vulnerabilities": {}}}


@pytest.mark.parametrize("report,exceptions,red", [
    (_report(lib="high"), [EXC], False),
    (_report(lib="moderate"), [], False),
    (_report(lib="high"), [], True),
    (_report(lib="critical"), [{**EXC, "directory": "anderes"}], True),
    (_report(lib="high"), [{**EXC, "expires": "2026-12-01"}], True),
    (_report(lib="high"), [{**EXC, "compensation": ""}], True),
    (_report(lib="high"), [{**EXC, "expires": "bald"}], True),
    ({"error": {"code": "ENOAUDIT"}}, [EXC], True),
    ({"vulnerabilities": {}}, [], True),
    ("kein json", [], True),
])
def test_gate_is_fail_closed(report, exceptions, red):
    errors, _notes = gate.evaluate(report, exceptions, "app", TODAY)
    assert bool(errors) is red, errors


def test_gate_reports_unused_exceptions_without_failing():
    errors, notes = gate.evaluate(_report(), [EXC], "app", TODAY)
    assert errors == [] and any("nicht mehr benoetigt" in n for n in notes)


def test_gate_cli_exit_codes(tmp_path):
    report, exc = tmp_path / "r.json", tmp_path / "e.json"
    report.write_text(json.dumps(_report(lib="high")), encoding="utf-8")
    exc.write_text(json.dumps([EXC]), encoding="utf-8")
    args = ["--report", str(report), "--exceptions", str(exc), "--directory", "app", "--today", "2026-12-03"]
    assert gate.main(args) == 0
    assert gate.main(args[:-1] + ["2026-12-18"]) == 1
    report.write_text("{kaputt", encoding="utf-8")
    assert gate.main(args) == 1
