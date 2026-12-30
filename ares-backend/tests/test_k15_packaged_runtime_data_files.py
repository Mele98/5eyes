"""K-15 (Kaeuferpruefung H-282): Datendateien des Laufzeitcodes liegen im Paket.

Befund: ``config/portfolio_data_policy.json`` und
``config/onsite_signature_policy.json`` standen nicht in der ``--add-data``-
Liste des EXE-Builds. Beide Lader behandeln "nicht ladbar" als "nie aktiv"
(fail-closed) -- im gepackten Produkt blieben Depotdaten-Freigabe und
Vor-Ort-Signatur damit unabhaengig vom Freigabestand gesperrt, und kein
Quelltest bemerkte es.

Die Tests bauen die EXE nicht. Sie pruefen statisch und in beide Richtungen:

* jede Datendatei, deren Name im Laufzeitcode als String-Konstante steht
  (also ueber einen Pfad relativ zum Backend-Root geladen wird), steht in den
  ``--add-data``-Listen von ``ares-desktop/scripts/build-backend.js`` -- oder
  in ``NOT_PACKAGED`` mit Begruendung;
* jede gelistete Datei existiert und landet im Paket am selben relativen Ort
  wie im Quellbaum (dort suchen die Lader);
* der Selbsttest der EXE (``packaging_selftest.RUNTIME_DATA_FILES``) prueft
  genau diese Dateien im Artefakt;
* ein nach der Liste nachgebautes Paket laedt beide Policies; ohne die Datei
  gilt die Policy als nicht aktiv (der Befund).
"""
from __future__ import annotations

import ast
import re
import shutil
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
BUILD_BACKEND_SCRIPT = BACKEND_ROOT.parent / "ares-desktop" / "scripts" / "build-backend.js"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import packaging_selftest  # noqa: E402

# Verzeichnisse ohne Laufzeitcode der EXE bzw. ohne gepackte Daten.
_NON_RUNTIME_DIRS = {"tests", "alembic", "scripts", "migrations", "build", "dist", ".venv", "venv",
                     "node_modules", "__pycache__", ".pytest_cache"}
_DATA_SUFFIXES = (".json", ".yaml", ".yml", ".sql")

# Datendateien, die der Laufzeitcode nennt, die aber bewusst NICHT im Paket
# liegen. Jede Ausnahme braucht eine Begruendung; neue Dateien gehoeren in die
# --add-data-Listen, nicht hierher.
NOT_PACKAGED: dict[str, str] = {
    "config/house_matrix_defaults.yaml": (
        "Der Lader faellt bei fehlender Datei auf wertgleiche Code-Defaults zurueck "
        "(test_house_matrix_yaml_loader.py::test_yaml_identical_to_hardcoded_fallback); "
        "kein Freigabe-/Sperrzustand haengt an der Datei."
    ),
    "core/presentation_rounding_golden.json": (
        "Golden-Vektor nur fuer Tests (load_golden/golden_vectors haben keinen "
        "Laufzeit-Aufrufer); die Rundungsregeln selbst sind Code."
    ),
}

K15_FILES = ("config/portfolio_data_policy.json", "config/onsite_signature_policy.json")


def _runtime_python_files() -> list[Path]:
    return sorted(
        p for p in BACKEND_ROOT.rglob("*.py")
        if not (set(p.relative_to(BACKEND_ROOT).parts) & _NON_RUNTIME_DIRS)
    )


def _data_files_by_name() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in BACKEND_ROOT.rglob("*"):
        rel = path.relative_to(BACKEND_ROOT)
        if set(rel.parts) & _NON_RUNTIME_DIRS or not path.is_file() or path.suffix not in _DATA_SUFFIXES:
            continue
        found.setdefault(path.name, []).append(rel.as_posix())
    return found


def _string_constants(tree: ast.AST) -> list[str]:
    """Alle String-Konstanten ausser Docstrings."""
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    return [
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    ]


def runtime_loaded_data_files(python_files: list[Path] | None = None) -> dict[str, set[str]]:
    """``{relativer Datenpfad: {Module, die den Dateinamen nennen}}``.

    Eine Datei gilt als zur Laufzeit geladen, sobald ihr Dateiname als
    String-Konstante (letztes Pfadsegment) in einem Laufzeitmodul steht --
    das deckt ``ROOT / "config" / "name.json"`` ebenso wie ``"config/name.json"``.
    Tragen mehrere Dateien denselben Namen (``pack.yaml`` je Land), gelten alle."""
    by_name = _data_files_by_name()
    loaded: dict[str, set[str]] = {}
    for py in python_files if python_files is not None else _runtime_python_files():
        tree = ast.parse(py.read_text(encoding="utf-8-sig"))
        for value in _string_constants(tree):
            if len(value) > 200 or not value.endswith(_DATA_SUFFIXES):
                continue
            name = value.replace("\\", "/").rsplit("/", 1)[-1]
            for rel in by_name.get(name, ()):
                loaded.setdefault(rel, set()).add(py.relative_to(BACKEND_ROOT).as_posix())
    return loaded


def _script_source() -> str:
    text = BUILD_BACKEND_SCRIPT.read_text(encoding="utf-8")
    return "\n".join(line.split("//", 1)[0] for line in text.splitlines())


def _js_list(name: str, script: str) -> list[str]:
    match = re.search(r"const " + re.escape(name) + r" = \[(.*?)\];", script, re.DOTALL)
    assert match, f"Liste {name} fehlt in build-backend.js"
    return re.findall(r"'([^']+)'", match.group(1))


def packaged_data_files(script: str | None = None) -> dict[str, str]:
    """``{Quelle relativ zu ares-backend: Zielordner im Paket}`` aus build-backend.js."""
    script = script if script is not None else _script_source()
    packaged: dict[str, str] = {}
    schema = re.search(r"'(ares_schema\.sql);(\.)'", script)
    assert schema, "ares_schema.sql fehlt als --add-data in build-backend.js"
    packaged[schema.group(1)] = "."
    for manifest in _js_list("jurisdictionPackManifests", script):
        packaged[manifest] = Path(manifest).parent.as_posix()
    # Eine Liste (``of name``) oder mehrere (``of [...a, ...b]``).
    config_loop = re.search(
        r"for \(const file of (\w+|\[[^\]]*\])\) \{\s*pyInstallerArgs\.push\('--add-data', "
        r"isWindows \? `\$\{file\};config` : `\$\{file\}:config`\);", script)
    assert config_loop, "config-Schleife (--add-data ...;config) fehlt in build-backend.js"
    for list_name in re.findall(r"\w+", config_loop.group(1)):
        for entry in _js_list(list_name, script):
            packaged[entry] = "config"
    return packaged


# ---------------------------------------------------------------------------
# Der Befund
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rel", K15_FILES)
def test_release_policy_files_are_packaged(rel):
    assert packaged_data_files().get(rel) == "config", f"{rel} fehlt als --add-data in build-backend.js"


def test_every_runtime_loaded_data_file_is_packaged():
    loaded = runtime_loaded_data_files()
    # Die Suche findet die bekannten Lader (sonst prueft der Test nichts).
    for rel in K15_FILES + ("config/processing_activities.json", "ares_schema.sql", "jurisdictions/ch/pack.yaml"):
        assert rel in loaded, f"Suche findet den Lader von {rel} nicht mehr"
    packaged = packaged_data_files()
    missing = {
        rel: sorted(modules) for rel, modules in loaded.items()
        if rel not in packaged and rel not in NOT_PACKAGED
    }
    assert not missing, (
        "Laufzeitcode laedt Datendateien, die nicht in der EXE liegen (in build-backend.js als "
        f"--add-data aufnehmen oder in NOT_PACKAGED begruenden): {missing}"
    )


def test_exemptions_are_real_and_not_stale():
    loaded = runtime_loaded_data_files()
    packaged = packaged_data_files()
    for rel, reason in NOT_PACKAGED.items():
        assert reason.strip()
        assert (BACKEND_ROOT / rel).is_file(), f"Ausnahme {rel} existiert nicht mehr"
        assert rel in loaded, f"Ausnahme {rel} wird vom Laufzeitcode nicht mehr genannt (entfernen)"
        assert rel not in packaged, f"{rel} ist gepackt und braucht keine Ausnahme"
    # Fail-closed-Lader duerfen nie ausgenommen sein.
    assert not set(K15_FILES) & set(NOT_PACKAGED)


def test_packaged_files_exist_and_keep_their_relative_location():
    for rel, target_dir in packaged_data_files().items():
        source = BACKEND_ROOT / rel
        assert source.is_file() and source.stat().st_size > 0, f"--add-data nennt fehlende Datei {rel}"
        # Die Lader bilden den Pfad relativ zum Backend-Root; im Paket muss die
        # Datei deshalb im selben Unterordner liegen.
        assert Path(rel).parent.as_posix() == target_dir, f"{rel} landet im Paket unter {target_dir}"


def test_exe_self_test_checks_exactly_the_packaged_files():
    assert set(packaging_selftest.RUNTIME_DATA_FILES) == set(packaged_data_files())
    assert list(packaging_selftest.RUNTIME_DATA_FILES) == sorted(packaging_selftest.RUNTIME_DATA_FILES)
    # Im Quellbaum liegt alles vor.
    assert packaging_selftest.missing_data_files() == []


def _simulated_bundle(tmp_path: Path, packaged: dict[str, str]) -> Path:
    """Paketinhalt (nur Datendateien) so, wie ihn die --add-data-Liste erzeugt."""
    bundle = tmp_path / "bundle"
    for rel, target_dir in packaged.items():
        target = bundle / target_dir / Path(rel).name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(BACKEND_ROOT / rel, target)
    return bundle


def test_bundle_built_from_the_list_loads_both_policies(tmp_path):
    from services.onsite_signature.policy import load_policy
    from services.portfolio_data_policy import load_portfolio_data_policy

    bundle = _simulated_bundle(tmp_path, packaged_data_files())
    assert packaging_selftest.missing_data_files(bundle) == []
    load_portfolio_data_policy(bundle / "config" / "portfolio_data_policy.json")
    load_policy(bundle / "config" / "onsite_signature_policy.json")


def test_bundle_without_the_policy_files_is_reported_and_policy_is_inactive(tmp_path, monkeypatch):
    """Der Zustand der EXE vor dem Fix: beide Dateien fehlen."""
    from services import portfolio_data_policy, portfolio_data_release_gate
    from services.portfolio_data_policy import PortfolioDataPolicyError

    old_list = {rel: target for rel, target in packaged_data_files().items() if rel not in K15_FILES}
    bundle = _simulated_bundle(tmp_path, old_list)
    assert packaging_selftest.missing_data_files(bundle) == sorted(K15_FILES)
    with pytest.raises(PortfolioDataPolicyError):
        portfolio_data_policy.load_portfolio_data_policy(bundle / "config" / "portfolio_data_policy.json")
    # ... und genau das wertet das Freigabe-Gate als "nie aktiv".
    monkeypatch.setattr(
        portfolio_data_policy, "_default_policy_path",
        lambda: bundle / "config" / "portfolio_data_policy.json",
    )
    policy, error = portfolio_data_release_gate.load_policy_state()
    assert policy is None and error


def test_self_test_fails_when_a_data_file_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(packaging_selftest, "_own_module_names", lambda: [])
    monkeypatch.setattr(packaging_selftest, "RUNTIME_MODULES", ())
    assert packaging_selftest.run_self_test()["ok"] is True
    monkeypatch.setattr(packaging_selftest, "missing_data_files", lambda root=None: ["config/portfolio_data_policy.json"])
    result = packaging_selftest.run_self_test()
    assert result["ok"] is False
    assert "data:config/portfolio_data_policy.json" in result["failures"]


# ---------------------------------------------------------------------------
# Die Suche selbst (damit ein gruener Test nicht aus dem falschen Grund gruen ist)
# ---------------------------------------------------------------------------

def test_scan_ignores_docstrings_and_finds_path_segments(tmp_path, monkeypatch):
    module = BACKEND_ROOT / "services" / "portfolio_data_policy.py"
    loaded = runtime_loaded_data_files([module])
    assert loaded == {"config/portfolio_data_policy.json": {"services/portfolio_data_policy.py"}}
    # Der Modul-Docstring nennt die Datei ebenfalls -- gezaehlt wird der Code.
    tree = ast.parse(module.read_text(encoding="utf-8"))
    assert "portfolio_data_policy.json" in _string_constants(tree)


def test_old_build_script_would_be_red():
    """Gegenprobe: ohne die neue Liste meldet die Pruefung genau die zwei Dateien."""
    script = _script_source()
    # d1chf2: die Schleife fuehrt zusaetzlich das Referenzpaket (bleibt in der Gegenprobe)
    old = script.replace("[...privacyConfigFiles, ...releasePolicyFiles, ...referenceDataFiles]",
                         "[...privacyConfigFiles, ...referenceDataFiles]")
    assert old != script
    packaged = packaged_data_files(old)
    missing = sorted(
        rel for rel in runtime_loaded_data_files() if rel not in packaged and rel not in NOT_PACKAGED
    )
    assert missing == sorted(K15_FILES)
