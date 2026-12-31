"""Import-Selbsttest der gepackten Backend-EXE (Release-Readiness H-180).

Aufruf: ``ares-api.exe --self-test-imports`` (oder ``python main.py
--self-test-imports``). Importiert jedes Modul der eigenen Pakete und die
Laufzeit-Abhaengigkeiten, die nur lazy geladen werden (Optimizer, PDF,
Statistik). Gibt eine JSON-Zeile aus und endet mit Exit 0 (alles importierbar)
bzw. 1 (mindestens ein Modul fehlt).

Hintergrund (Befund EXE-01, 2026-11-21): PyInstaller uebersah
``scipy._external.array_api_compat.numpy.fft`` (neu in scipy 1.18). Die
gepackte EXE fiel dadurch beim Strategielauf still vom stochastischen
Optimizer auf den House-Matrix-Default zurueck ("Stochastic optimizer module
not importable"), waehrend alle Quelltests gruen waren. Lazy Imports in
``try/except ImportError`` sind fuer die statische Analyse unsichtbar; nur ein
Import im gepackten Artefakt selbst deckt sie auf.

K-15 (Kaeuferpruefung H-282): zusaetzlich muss jede Datendatei, die
Laufzeitcode ueber einen gepackten Pfad liest (``RUNTIME_DATA_FILES``), im
Artefakt liegen. ``portfolio_data_policy.json`` und
``onsite_signature_policy.json`` fehlten in der EXE; "nicht ladbar" gilt dort
als "nie aktiv", ohne dass ein Quelltest es bemerkte.

Keine Datenbank, kein Netz, kein Schreibzugriff: nur ``importlib`` und
Existenzpruefungen.
"""
from __future__ import annotations

import importlib
import json
import os
import pkgutil
import sys
from pathlib import Path

# Eigene Pakete: jedes Untermodul muss im Paket liegen und importierbar sein.
OWN_PACKAGES: tuple[str, ...] = ("core", "services", "routers", "models", "schemas", "jurisdictions")

# Lazy geladene Fremdmodule, ohne die die Kernkette still degradiert.
RUNTIME_MODULES: tuple[str, ...] = (
    "numpy.linalg",
    "numpy.fft",
    "scipy.optimize",
    "scipy.stats",
    "scipy.linalg",
    "scipy.special",
    "scipy.interpolate",
    "services.optimizer.solver",
    "services.optimizer.constraints",
    "reportlab.pdfgen.canvas",
    "reportlab.platypus",
)

# Nur im gepackten Artefakt Pflicht (Quell-/Test-Umgebungen haben den Treiber nicht immer).
FROZEN_RUNTIME_MODULES: tuple[str, ...] = ("sqlcipher3",)

# K-15: Datendateien, die Laufzeitcode relativ zum Backend-Root liest (in der
# EXE: Entpackordner). Gleichlauf mit den --add-data-Listen in
# ares-desktop/scripts/build-backend.js und mit dem Code selbst:
# tests/test_k15_packaged_runtime_data_files.py.
RUNTIME_DATA_FILES: tuple[str, ...] = (
    "ares_schema.sql",
    "config/onsite_signature_policy.json",
    "config/outbound_processing_manifest.json",
    "config/portfolio_data_policy.json",
    "config/processing_activities.json",
    "config/reference_returns_sbi_aaa_bbb_tr.json",
    "config/stress_model_bonds_chf.json",
    "config/stress_model_releases.json",
    "jurisdictions/ch/documents/de-CH/cost_disclosure.yaml",
    "jurisdictions/ch/documents/de-CH/legal.yaml",
    "jurisdictions/ch/pack.yaml",
)


# K-16: LGPL-Pakete duerfen nicht in der Ein-Datei-EXE stecken (dort koennte man
# sie nicht ersetzen). Im Artefakt muessen sie aus dem Ordner ``lgpl`` neben der
# EXE geladen werden (packaging_lgpl_rthook.py); die Paket-Metadaten ebenso.
LGPL_EXTERNAL_MODULES: tuple[str, ...] = ("frozendict", "psycopg", "psycopg_binary")
LGPL_EXTERNAL_DISTRIBUTIONS: tuple[str, ...] = ("frozendict", "psycopg", "psycopg-binary")

# Module, die eine optionale, nicht gebuendelte Abhaengigkeit brauchen und das
# selbst sauber abfangen. Leer: jede Ausnahme braucht eine Begruendung hier.
OPTIONAL_MODULES: dict[str, str] = {}


def _own_module_names() -> list[str]:
    names: list[str] = []
    for package in OWN_PACKAGES:
        module = importlib.import_module(package)
        names.append(package)
        for info in pkgutil.walk_packages(module.__path__, package + "."):
            names.append(info.name)
    return names


def missing_data_files(root: Path | None = None) -> list[str]:
    """Eintraege aus ``RUNTIME_DATA_FILES``, die unter ``root`` fehlen oder
    leer sind. ``root``: Backend-Root (Quellbetrieb) bzw. Entpackordner (EXE)
    -- derselbe Ort, von dem aus die Lader ihre Pfade bilden."""
    base = Path(root) if root is not None else Path(__file__).resolve().parent
    missing = []
    for rel in RUNTIME_DATA_FILES:
        target = base / rel
        try:
            present = target.is_file() and target.stat().st_size > 0
        except OSError:
            present = False
        if not present:
            missing.append(rel)
    return missing


def check_lgpl_external(executable: str | None = None) -> dict[str, str]:
    """Befunde je LGPL-Paket: leer, wenn jedes aus ``<EXE-Ordner>/lgpl`` kommt."""
    from importlib import metadata

    base = os.path.join(os.path.dirname(os.path.abspath(executable or sys.executable)), "lgpl")
    prefix = os.path.normcase(base) + os.sep
    problems: dict[str, str] = {}
    for name in LGPL_EXTERNAL_MODULES:
        try:
            module = importlib.import_module(name)
        except BaseException as exc:  # noqa: BLE001 - jede Ausnahme ist ein Befund
            problems[name] = f"{type(exc).__name__}: {exc}"[:300]
            continue
        origin = os.path.normcase(os.path.abspath(getattr(module, "__file__", "") or ""))
        if not origin.startswith(prefix):
            problems[name] = "nicht aus dem Ordner lgpl geladen (in der EXE eingebettet?)"
    for dist in LGPL_EXTERNAL_DISTRIBUTIONS:
        try:
            metadata.version(dist)
        except BaseException as exc:  # noqa: BLE001
            problems[f"metadata:{dist}"] = f"{type(exc).__name__}: {exc}"[:300]
    return problems


def run_self_test() -> dict:
    failures: dict[str, str] = {}
    checked: list[str] = []
    try:
        candidates = _own_module_names()
    except BaseException as exc:  # noqa: BLE001 - jede Ausnahme ist ein Befund
        return {"ok": False, "checked": 0, "failures": {"<walk>": f"{type(exc).__name__}: {exc}"}}
    # EXE-P (H-187): die gepackte EXE startet nur mit SQLCipher -- im Artefakt Pflicht.
    frozen_only = list(FROZEN_RUNTIME_MODULES) if getattr(sys, "frozen", False) else []
    for name in list(RUNTIME_MODULES) + frozen_only + candidates:
        if name in checked:
            continue
        checked.append(name)
        try:
            importlib.import_module(name)
        except BaseException as exc:  # noqa: BLE001 - jede Ausnahme ist ein Befund
            if name not in OPTIONAL_MODULES:
                failures[name] = f"{type(exc).__name__}: {exc}"[:300]
    for rel in missing_data_files():
        failures["data:" + rel] = "FileNotFoundError: Datendatei fehlt im Paket"
    own = sum(1 for n in checked if n.split(".", 1)[0] in OWN_PACKAGES)
    lgpl_external: list[str] = []
    if getattr(sys, "frozen", False):
        for name, problem in check_lgpl_external().items():
            failures[f"lgpl:{name}"] = problem
        lgpl_external = list(LGPL_EXTERNAL_MODULES)
    return {"ok": not failures, "checked": len(checked), "own_modules": own,
            "frozen": bool(getattr(sys, "frozen", False)), "failures": failures,
            "lgpl_external": lgpl_external}


def main() -> int:
    result = run_self_test()
    print("ARES_SELF_TEST_IMPORTS " + json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
