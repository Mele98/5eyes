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
        assert all(entry.get(key) for key in gate.BOUND), entry
        assert dt.date.fromisoformat(entry["reviewed"]) <= dt.date.fromisoformat(entry["expires"])
        assert "@" not in entry["owner"], "Rolle statt Person/E-Mail"
        assert all(gate.ADVISORY_ID.fullmatch(a) for a in entry["advisories"]), entry["advisories"]


def test_h291_registered_exceptions_match_the_lockfile():
    """H-291 §3.3: jede Ausnahme belegt exakt die im Lockfile installierte Version."""
    entries = json.loads((ROOT / ".github" / "dependency-exceptions.json").read_text(encoding="utf-8"))
    for entry in entries:
        if entry.get("ecosystem") == "pypi":
            continue  # H-302: eigener Test gegen die hashgebundenen Python-Locks
        lock = json.loads((ROOT / entry["directory"] / "package-lock.json").read_text(encoding="utf-8"))
        copies = {path: meta["version"] for path, meta in lock["packages"].items()
                  if path.endswith("node_modules/" + entry["package"])}
        assert copies == entry["installed"], (entry["package"], copies)


# ------------------------------------------------------------------ Gate

TODAY = dt.date(2026, 12, 3)
GHSA_A, GHSA_B, GHSA_NEW = "GHSA-aaaa-bbbb-cccc", "GHSA-2222-3333-4444", "GHSA-9999-8888-7777"
EXC = {"directory": "app", "package": "lib", "reason": "r", "exposure": "e", "compensation": "c",
       "owner": "Release-Verantwortlicher", "reviewed": "2026-12-02", "expires": "2026-12-17", "upgrade_path": "u",
       "installed": {"node_modules/lib": "1.2.3"}, "advisories": [GHSA_A, GHSA_B], "severity": "high"}
LOCK = {"lockfileVersion": 3, "packages": {"": {}, "node_modules/lib": {"version": "1.2.3"},
                                           "node_modules/x/node_modules/lib": {"version": "1.2.4"}}}


def _adv(ghsa, sev="high"):
    return {"source": 1, "name": "lib", "url": f"https://github.com/advisories/{ghsa}", "severity": sev}


def _report(nodes=None, via=None, **vulns):
    return {"vulnerabilities": {name: {"severity": sev, "nodes": nodes or [f"node_modules/{name}"],
                                       "via": via if via is not None else [_adv(GHSA_A), _adv(GHSA_B, "moderate")]}
                                for name, sev in vulns.items()},
            "metadata": {"vulnerabilities": {}}}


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
    errors, _notes = gate.evaluate(report, exceptions, "app", TODAY, LOCK)
    assert bool(errors) is red, errors


def _without(key):
    return {k: v for k, v in EXC.items() if k != key}


@pytest.mark.parametrize("case,report,exceptions,lock", [
    # andere installierte Version als die gepruefte
    ("version", _report(lib="high"), [{**EXC, "installed": {"node_modules/lib": "1.2.2"}}], LOCK),
    ("version-lock", _report(lib="high"), [EXC],
     {"packages": {"node_modules/lib": {"version": "1.2.5"}}}),
    # Bereich statt installierter Version (der Befund an #1085)
    ("range", _report(lib="high"), [{**EXC, "installed": {"node_modules/lib": "^1.2.3"}}], LOCK),
    # zusaetzliche, nicht gepruefte Kopie
    ("extra-copy", _report(nodes=["node_modules/lib", "node_modules/x/node_modules/lib"], lib="high"), [EXC], LOCK),
    # Installationsort fehlt im Lockfile / kein Lockfile
    ("no-node", _report(nodes=["node_modules/y/node_modules/lib"], lib="high"), [EXC], LOCK),
    ("no-lock", _report(lib="high"), [EXC], None),
    # neue Advisory, obwohl das Paket ausgenommen ist
    ("new-advisory", _report(via=[_adv(GHSA_A), _adv(GHSA_B), _adv(GHSA_NEW, "moderate")], lib="high"), [EXC], LOCK),
    ("unidentified", _report(via=[_adv(GHSA_A), {"source": 7, "url": "", "severity": "high"}], lib="high"),
     [EXC], LOCK),
    # fehlende Pflichtfelder (alte Form ohne Bindung eingeschlossen)
    ("no-installed", _report(lib="high"), [_without("installed")], LOCK),
    ("no-advisories", _report(lib="high"), [_without("advisories")], LOCK),
    ("empty-advisories", _report(lib="high"), [{**EXC, "advisories": []}], LOCK),
    ("bad-advisory-id", _report(lib="high"), [{**EXC, "advisories": [GHSA_A, GHSA_B, "irgendwas"]}], LOCK),
    ("no-reviewed", _report(lib="high"), [_without("reviewed")], LOCK),
    ("no-owner", _report(lib="high"), [_without("owner")], LOCK),
    ("owner-email", _report(lib="high"), [{**EXC, "owner": "jemand@example.org"}], LOCK),
    ("reviewed-future", _report(lib="high"), [{**EXC, "reviewed": "2026-12-04"}], LOCK),
    ("legacy-format", _report(lib="high"), [{k: EXC[k] for k in ("directory", "package", "reason", "exposure",
                                                                  "compensation", "owner", "expires",
                                                                  "upgrade_path")}], LOCK),
    # Codex H-297b F8: Schweregrad gestiegen (high -> critical) bei gleichen Kennungen
    ("severity-raised", _report(lib="critical"), [EXC], LOCK),
    ("no-severity", _report(lib="high"), [_without("severity")], LOCK),
    ("bad-severity", _report(lib="high"), [{**EXC, "severity": "moderate"}], LOCK),
    # abgelaufen bleibt rot, auch wenn alles andere passt
    ("expired", _report(lib="high"), [{**EXC, "expires": "2026-12-02"}], LOCK),
])
def test_h291_exception_is_bound_to_version_and_advisories(case, report, exceptions, lock):
    errors, _notes = gate.evaluate(report, exceptions, "app", TODAY, lock)
    assert errors, case


def test_h291_exact_match_stays_green_and_reports_stale_advisories():
    errors, notes = gate.evaluate(_report(lib="high"), [EXC], "app", TODAY, LOCK)
    assert errors == [] and any("gedeckt" in n for n in notes)
    errors, notes = gate.evaluate(_report(via=[_adv(GHSA_A)], lib="high"), [EXC], "app", TODAY, LOCK)
    assert errors == [] and any("nicht mehr gemeldet" in n and GHSA_B in n for n in notes)


def test_h297b_reviewed_critical_covers_high_and_critical():
    """F8: die Bindung ist eine Obergrenze -- ein als critical geprueftes Paket
    bleibt bei critical und high gedeckt, ein als high geprueftes nur bei high."""
    critical = {**EXC, "severity": "critical"}
    for reported in ("high", "critical"):
        errors, _notes = gate.evaluate(_report(lib=reported), [critical], "app", TODAY, LOCK)
        assert errors == [], (reported, errors)
    errors, _notes = gate.evaluate(_report(lib="critical"), [EXC], "app", TODAY, LOCK)
    assert any("Schweregrad gestiegen" in e for e in errors), errors


def test_gate_reports_unused_exceptions_without_failing():
    errors, notes = gate.evaluate(_report(), [EXC], "app", TODAY, LOCK)
    assert errors == [] and any("nicht mehr benoetigt" in n for n in notes)


def test_gate_cli_exit_codes(tmp_path):
    report, exc, lock = tmp_path / "r.json", tmp_path / "e.json", tmp_path / "package-lock.json"
    report.write_text(json.dumps(_report(lib="high")), encoding="utf-8")
    exc.write_text(json.dumps([EXC]), encoding="utf-8")
    lock.write_text(json.dumps(LOCK), encoding="utf-8")
    base = ["--report", str(report), "--exceptions", str(exc), "--directory", "app"]
    args = base + ["--lockfile", str(lock), "--today", "2026-12-03"]
    assert gate.main(args) == 0
    assert gate.main(args[:-1] + ["2026-12-18"]) == 1
    assert gate.main(base + ["--lockfile", str(tmp_path / "fehlt.json"), "--today", "2026-12-03"]) == 1
    lock.write_text(json.dumps({"packages": {"node_modules/lib": {"version": "1.2.4"}}}), encoding="utf-8")
    assert gate.main(args) == 1
    lock.write_text(json.dumps(LOCK), encoding="utf-8")
    report.write_text("{kaputt", encoding="utf-8")
    assert gate.main(args) == 1


def test_h291_workflow_passes_the_directory_lockfile():
    """Der Job liest das Lockfile des geprueften Verzeichnisses (Standard des Gates)."""
    text = (ROOT / ".github" / "workflows" / "dependency_audit.yml").read_text(encoding="utf-8")
    assert '--directory "${{ matrix.dir }}"' in text and "--lockfile" not in text


# ------------------------------------------------------------------ H-302: pip-audit durch das Gate

PIP_EXC = {"ecosystem": "pypi", "directory": "ares-backend", "package": "pillow", "reason": "r", "exposure": "e",
           "compensation": "c", "owner": "Release-Verantwortlicher", "reviewed": "2026-12-02",
           "expires": "2026-12-17", "upgrade_path": "u", "installed": {"pillow": "13.0.0"},
           "advisories": ["CVE-2026-137940", "GHSA-rr9w-vmjp-9cg9"], "severity": "moderate"}
CVE_NEW = "CVE-2026-999999"


def _vuln(vid="CVE-2026-137940", aliases=("GHSA-rr9w-vmjp-9cg9",), fix=()):
    return {"id": vid, "fix_versions": list(fix), "aliases": list(aliases), "description": "d"}


def _pip(version="13.0.0", vulns=None, name="pillow", **extra):
    return {"dependencies": [{"name": "reportlab", "version": "4.5.1", "vulns": []},
                             {"name": name, "version": version,
                              "vulns": [_vuln()] if vulns is None else vulns, **extra}],
            "fixes": []}


def test_h302_pip_audit_exact_exception_is_green():
    errors, notes = gate.evaluate_pip_audit(_pip(), [PIP_EXC], "ares-backend", TODAY, 1)
    assert errors == [] and any("gedeckt" in n for n in notes), errors
    # Kennung nur als Alias gemeldet (pip-audit waehlt die Primaerkennung selbst)
    errors, _ = gate.evaluate_pip_audit(_pip(vulns=[_vuln("GHSA-rr9w-vmjp-9cg9", ("CVE-2026-137940",))]),
                                        [PIP_EXC], "ares-backend", TODAY, 1)
    assert errors == []
    # sauberer Bericht ohne Fund bleibt gruen
    errors, _ = gate.evaluate_pip_audit(_pip(vulns=[]), [PIP_EXC], "ares-backend", TODAY, 0)
    assert errors == []


@pytest.mark.parametrize("case,report,exceptions,exit_code", [
    # Ausgangslage 22.12.: Fund ohne Ausnahme
    ("no-exception", _pip(), [], 1),
    # Mutation: andere Version als die gepruefte
    ("other-version", _pip(version="13.0.1"), [PIP_EXC], 1),
    ("wrong-installed", _pip(), [{**PIP_EXC, "installed": {"pillow": "12.3.0"}}], 1),
    ("range-installed", _pip(), [{**PIP_EXC, "installed": {"pillow": ">=13"}}], 1),
    # neue Kennung beim ausgenommenen Paket
    ("new-cve", _pip(vulns=[_vuln(), _vuln(CVE_NEW, ())]), [PIP_EXC], 1),
    ("only-new-cve", _pip(vulns=[_vuln(CVE_NEW, ())]), [PIP_EXC], 1),
    # sobald ein Fix existiert: anheben statt ausnehmen
    ("fix-available", _pip(vulns=[_vuln(fix=("13.0.1",))]), [PIP_EXC], 1),
    # Ausnahme fuer ein anderes Paket / Verzeichnis / Oekosystem deckt nicht
    ("other-package", _pip(name="lxml"), [PIP_EXC], 1),
    ("other-directory", _pip(), [{**PIP_EXC, "directory": "anderes"}], 1),
    ("npm-entry", _pip(), [{k: v for k, v in PIP_EXC.items() if k != "ecosystem"}], 1),
    # Pflichtangaben/Frist/Rolle
    ("expired", _pip(), [{**PIP_EXC, "expires": "2026-12-02"}], 1),
    ("no-compensation", _pip(), [{**PIP_EXC, "compensation": ""}], 1),
    ("no-severity", _pip(), [{k: v for k, v in PIP_EXC.items() if k != "severity"}], 1),
    ("bad-severity", _pip(), [{**PIP_EXC, "severity": "egal"}], 1),
    ("owner-email", _pip(), [{**PIP_EXC, "owner": "jemand@example.org"}], 1),
    ("reviewed-future", _pip(), [{**PIP_EXC, "reviewed": "2026-12-04"}], 1),
    ("bad-advisory-id", _pip(), [{**PIP_EXC, "advisories": ["irgendwas"]}], 1),
    # Scanner: Fehler ohne Fund, leerer/fehlender Bericht, uebersprungenes Paket
    ("scanner-error", _pip(vulns=[]), [PIP_EXC], 1),
    ("empty-report", {"dependencies": [], "fixes": []}, [PIP_EXC], 0),
    ("no-report", "kein json", [PIP_EXC], 0),
    ("skipped", _pip(vulns=[], skip_reason="nicht auf PyPI"), [PIP_EXC], 0),
])
def test_h302_pip_audit_gate_is_fail_closed(case, report, exceptions, exit_code):
    errors, _notes = gate.evaluate_pip_audit(report, exceptions, "ares-backend", TODAY, exit_code)
    assert errors, case


def test_h302_registered_pypi_exceptions_match_the_hashed_locks():
    """Jede Python-Ausnahme belegt exakt die in den ausgelieferten Locks gepinnte Version."""
    entries = [e for e in json.loads((ROOT / ".github" / "dependency-exceptions.json").read_text(encoding="utf-8"))
               if e.get("ecosystem") == "pypi"]
    assert entries, "H-302: Pillow-Ausnahme erwartet"
    for entry in entries:
        (package, version), = entry["installed"].items()
        assert package == entry["package"]
        pins = set()
        for lock in ("requirements-release.lock", "requirements-server.lock"):
            text = (ROOT / entry["directory"] / lock).read_text(encoding="utf-8")
            pins |= set(re.findall(rf"^{re.escape(package)}==(\S+)", text, flags=re.M | re.I))
        assert pins == {version}, (package, pins)
        errors, _ = gate.evaluate_pip_audit(_pip(version=version), [entry], entry["directory"],
                                            dt.date.fromisoformat(entry["reviewed"]), 1)
        assert errors == [], errors


def test_h302_backend_never_uses_pillow_directly():
    """Kompensation der Pillow-Ausnahme: Ares verarbeitet keine Bilder selbst (kein PIL, kein ImageMath)."""
    hits = []
    for path in (ROOT / "ares-backend").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if "/tests/" in rel or "/.venv" in rel or "/site-packages/" in rel:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"^\s*(from|import)\s+PIL\b|ImageMath", text, flags=re.M):
            hits.append(rel)
    assert hits == []


def test_h302_every_pip_audit_step_goes_through_the_gate():
    text = (ROOT / ".github" / "workflows" / "dependency_audit.yml").read_text(encoding="utf-8")
    runs = re.findall(r"^\s*pip-audit -r (\S+)(.*)$", text, flags=re.M)
    assert len(runs) == 6, runs
    for req, opts in runs:
        assert "-f json" in opts and "--ignore-vuln" not in opts, req
    assert "-f markdown" not in text and "--ignore-vuln" not in text
    assert text.count("--format pip-audit --scanner-exit \"$rc\"") == 6
    assert text.count('rm -f "$report"') == 6


def test_h302_pip_audit_cli(tmp_path):
    report, exc = tmp_path / "r.json", tmp_path / "e.json"
    report.write_text(json.dumps(_pip()), encoding="utf-8")
    exc.write_text(json.dumps([PIP_EXC]), encoding="utf-8")
    base = ["--format", "pip-audit", "--report", str(report), "--exceptions", str(exc),
            "--directory", "ares-backend", "--today", "2026-12-03"]
    assert gate.main(base + ["--scanner-exit", "1"]) == 0
    assert gate.main(base[:-1] + ["2026-12-18", "--scanner-exit", "1"]) == 1
    assert gate.main(base[:3] + [str(tmp_path / "fehlt.json")] + base[4:]) == 1
    report.write_text(json.dumps(_pip(version="13.0.1")), encoding="utf-8")
    assert gate.main(base + ["--scanner-exit", "1"]) == 1


# ------------------------------------------------------------------ H-302: nur abgeleitet betroffene Pakete

def _derived_report(lib="high", dep="high", top="high", dep_via=("lib",), top_via=("dep", "lib")):
    report = _report(lib=lib)
    report["vulnerabilities"]["dep"] = {"severity": dep, "nodes": ["node_modules/dep"], "via": list(dep_via)}
    report["vulnerabilities"]["top"] = {"severity": top, "nodes": ["node_modules/top"], "via": list(top_via)}
    return report


def test_h302_derived_findings_are_covered_through_their_source():
    errors, notes = gate.evaluate(_derived_report(), [EXC], "app", TODAY, LOCK)
    assert errors == [], errors
    assert sum("nur ueber" in n for n in notes) == 2, notes


@pytest.mark.parametrize("case,report,exceptions", [
    # Quelle ohne Ausnahme: Quelle UND Abgeleitete rot
    ("source-uncovered", _derived_report(), []),
    # Quelle deckt nicht (andere Version) -> Abgeleitete auch nicht
    ("source-wrong-version", _derived_report(), [{**EXC, "installed": {"node_modules/lib": "1.2.2"}}]),
    # Quelle fehlt im Bericht
    ("source-missing", _derived_report(dep_via=("lib", "unbekannt")), [EXC]),
    # Abgeleitete Meldung hoeher als jede Quelle (inkonsistent)
    ("severity-above-source", _derived_report(lib="high", dep="critical", top_via=("dep",)), [EXC]),
    # nur nicht blockierende Quellen, trotzdem high gemeldet
    ("only-moderate-source", _derived_report(lib="moderate", dep="high"), [EXC]),
    # eigene Advisory neben Paketverweis bleibt ausnahmepflichtig
    ("mixed-via", _derived_report(dep_via=("lib", _adv(GHSA_NEW))), [EXC]),
])
def test_h302_derived_findings_stay_fail_closed(case, report, exceptions):
    errors, _notes = gate.evaluate(report, exceptions, "app", TODAY, LOCK)
    assert any("dep" in e or "top" in e for e in errors), (case, errors)
    if case == "mixed-via":  # eigene Advisory: Ausnahmepflicht, keine Ableitung
        assert "app: dep (high) ohne gueltige Ausnahme" in errors, errors


# int4d: Die plist-Ausnahme ist aus .github/dependency-exceptions.json entfernt --
# das Gate meldete sie ab #1192 als «wird nicht mehr benoetigt» (npm audit meldet
# GHSA-rwwr-mcmf-whxp fuer plist 3.1.0 nicht mehr). Der Test prueft weiter die
# Ableitungslogik des Gates mit dem realen Bericht vom 22.12. und der damaligen
# Ausnahme als festem Eintrag (Stand 2026-12-22).
PLIST_EXCEPTION_2026_12_22 = {
    "directory": "ares-desktop",
    "package": "plist",
    "installed": {
        "node_modules/plist": "3.1.0"
    },
    "severity": "high",
    "advisories": [
        "GHSA-rwwr-mcmf-whxp"
    ],
    "reason": "GHSA-rwwr-mcmf-whxp (CVE-2026-124078, GitHub-geprueft 2026-12-21): unkontrollierte Rekursion im Parser fuer binaere Property-Listen (parseBinary), behoben in plist 5.0.1. app-builder-lib (electron-builder 26.18.0, aktuell) pinnt plist exakt 3.1.0, @electron/osx-sign und @electron/universal verlangen ^3; plist 5 ist ein ESM-only-Major. Ein Override wuerde den Build brechen. plist 3.1.0 enthaelt keinen Binaer-Parser (nur lib/parse.js fuer XML, lib/build.js) -- der betroffene Code ist in der installierten Version nicht vorhanden. Im Lockfile genau eine Kopie: node_modules/plist 3.1.0 (dev).",
    "exposure": "Nur Build-Werkzeug (devDependency von electron-builder), nur in macOS-Pfaden (Signatur, Universal-Build, Info.plist); Ares baut ausschliesslich Windows (nsis, portable). Nichts davon laeuft beim Kunden, keine fremden plist-Dateien.",
    "compensation": "Build nur aus gepinntem Checkout (40-Hex-Actions, persist-credentials:false), Packaging-Smoke prueft das Artefakt. Ausnahme gebunden an plist 3.1.0 und genau diese Kennung; abhaengige Pakete (app-builder-lib, @electron/osx-sign, @electron/universal) sind nur ueber plist betroffen und werden vom Gate ueber diese Ausnahme gedeckt, sonst rot.",
    "owner": "Release-Verantwortlicher",
    "reviewed": "2026-12-22",
    "expires": "2027-01-19",
    "upgrade_path": "plist >= 5.0.1 sobald electron-builder/app-builder-lib es zulassen (Dependabot); Packaging-Smoke als Abnahme"
}


def test_h302_plist_exception_covers_the_reported_chain():
    """Realer Bericht vom 22.12. (gekuerzt): plist direkt, drei Pakete nur ueber plist."""
    entries = [PLIST_EXCEPTION_2026_12_22]
    lock = json.loads((ROOT / "ares-desktop" / "package-lock.json").read_text(encoding="utf-8"))
    plist = {"severity": "high", "nodes": ["node_modules/plist"],
             "via": [{"source": 1, "name": "plist", "severity": "high",
                      "url": "https://github.com/advisories/GHSA-rwwr-mcmf-whxp"}]}
    vulns = {"plist": plist, "minimatch": {"severity": "moderate", "nodes": [], "via": []},
             "@electron/osx-sign": {"severity": "high", "nodes": ["node_modules/@electron/osx-sign"], "via": ["plist"]},
             "@electron/universal": {"severity": "high", "nodes": ["node_modules/@electron/universal"],
                                     "via": ["minimatch", "plist"]},
             "app-builder-lib": {"severity": "high", "nodes": ["node_modules/app-builder-lib"],
                                 "via": ["@electron/osx-sign", "@electron/universal", "minimatch", "plist"]}}
    report = {"vulnerabilities": vulns, "metadata": {"vulnerabilities": {}}}
    errors, _ = gate.evaluate(report, entries, "ares-desktop", dt.date(2026, 12, 22), lock)
    assert errors == [], errors
    plist["via"].append({"source": 2, "name": "plist", "severity": "high",
                         "url": "https://github.com/advisories/GHSA-9999-8888-7777"})
    errors, _ = gate.evaluate(report, entries, "ares-desktop", dt.date(2026, 12, 22), lock)
    assert len(errors) == 4, errors  # neue Kennung: plist und alle drei Abgeleiteten rot
