"""K-16 (Kaeuferpruefung H-282): Drittlizenzen, LGPL-Austauschweg, Kursquellen-Hinweis.

Der Test ist rot, wenn
- eine ausgelieferte Abhaengigkeit (Lockdateien) im Inventar bzw. in
  THIRD_PARTY_NOTICES.md fehlt oder mit anderer Version dort steht,
- eine Lizenz unbekannt oder nicht auf der Positivliste ist (GPL ohne Ausnahme),
- ein Lizenztext fehlt oder (L)GPL ohne gepruefte Einordnung erwaehnt,
- die Hinweisdatei nicht dem Inventar entspricht,
- die Hinweisdatei nicht in EXE/Installer/Server-Image gelangt,
- ein LGPL-Paket in die Ein-Datei-EXE eingebettet wuerde statt ersetzbar daneben zu liegen.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from importlib import metadata
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
DESKTOP = ROOT / "ares-desktop"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gen = _load("k16_generate_third_party_notices", ROOT / "scripts" / "generate_third_party_notices.py")
rthook = _load("k16_packaging_lgpl_rthook", BACKEND / "packaging_lgpl_rthook.py")


@pytest.fixture(scope="module")
def inventory():
    return gen.load_inventory()


def _component(inventory, ecosystem: str, name: str) -> dict:
    return next(c for c in inventory[0]["components"] if c["ecosystem"] == ecosystem and c["name"] == name)


# --- Vollstaendigkeit und Positivliste -------------------------------------------
def test_inventory_and_notices_are_complete_and_current(inventory):
    assert gen.check(*inventory) == []


def test_every_locked_dependency_is_listed_with_its_version(inventory):
    notices = (BACKEND / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    python = gen.shipped_python()
    npm = gen.shipped_npm()
    assert len(python) >= 60 and len(npm) >= 60, "Lockdateien nicht gelesen (still leere Pruefung)"
    for name, entry in python.items():
        assert f"| `{name}` (Python) | {entry['version']} |" in notices, name
        assert f"### {name} {entry['version']} (Python)" in notices, name
    for (name, version) in npm:
        assert f"| `{name}` (npm) | {version} |" in notices, name
    # Stichproben: Laufzeit der Shell (Entwicklungsabhaengigkeit, aber ausgeliefert),
    # SQLCipher-Treiber, eingecheckte Chart-Bibliothek.
    assert ("electron", next(v for (n, v) in npm if n == "electron")) in npm
    assert "sqlcipher3" in python and "| `chart.js` (npm) | 4.4.1 |" in notices


def test_every_license_is_known_and_allowed(inventory):
    statuses = {}
    for component in inventory[0]["components"]:
        status, _detail = gen.classify(component)
        statuses.setdefault(status, []).append(component["name"])
    assert not statuses.get("unknown") and not statuses.get("forbidden"), statuses
    assert sorted(statuses["lgpl"]) == ["frozendict", "psycopg", "psycopg-binary"]
    assert sorted(statuses["exception"]) == ["pyinstaller", "pyinstaller-hooks-contrib"]
    assert statuses["file-copyleft"] == ["certifi"]


@pytest.mark.parametrize("spdx,expected", [
    ("MIT", "permissive"), ("Apache-2.0 OR BSD-3-Clause", "permissive"),
    ("BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0", "permissive"),
    ("MPL-2.0", "file-copyleft"), ("LGPL-3.0-only", "lgpl"), ("MIT OR GPL-3.0-only", "permissive"),
    ("GPL-3.0-only", "forbidden"), ("GPL-2.0-or-later", "forbidden"), ("AGPL-3.0-only", "forbidden"),
    ("MIT AND GPL-2.0-only", "forbidden"), ("SSPL-1.0", "forbidden"),
    ("GPL-2.0-or-later WITH Bootloader-exception", "forbidden"),  # Ausnahme gilt nur fuer pyinstaller
    ("UNKNOWN", "unknown"), ("", "unknown"), ("Proprietary", "forbidden"),
])
def test_license_policy(spdx, expected):
    assert gen.classify({"ecosystem": "pypi", "name": "beispiel", "spdx": spdx})[0] == expected


def test_bootloader_exception_only_for_the_build_tool():
    spdx = "GPL-2.0-or-later WITH Bootloader-exception"
    assert gen.classify({"ecosystem": "pypi", "name": "pyinstaller", "spdx": spdx})[0] == "exception"
    assert gen.classify({"ecosystem": "pypi", "name": "pyinstaller", "spdx": "GPL-2.0-or-later"})[0] == "forbidden"


def _mutated(inventory, mutate):
    data, texts = copy.deepcopy(inventory[0]), dict(inventory[1])
    mutate(data, texts)
    return [p for p in gen.check(data, texts) if "ist nicht aktuell" not in p]


def test_missing_dependency_is_reported(inventory):
    def drop(data, _texts):
        data["components"] = [c for c in data["components"] if c["name"] != "fastapi"]
    problems = _mutated(inventory, drop)
    assert any(p.startswith("fehlt im Inventar: pypi fastapi") for p in problems), problems


def test_version_drift_is_reported(inventory):
    def bump(data, _texts):
        _component((data, None), "npm", "react")["version"] = "0.0.1"
    problems = _mutated(inventory, bump)
    assert any("fehlt im Inventar: npm react" in p for p in problems), problems
    assert any("nicht mehr ausgeliefert, aber im Inventar: npm react 0.0.1" in p for p in problems), problems


@pytest.mark.parametrize("spdx", ["GPL-3.0-only", "AGPL-3.0-or-later", "UNKNOWN"])
def test_forbidden_or_unknown_license_is_reported(inventory, spdx):
    def relicense(data, _texts):
        _component((data, None), "pypi", "requests")["spdx"] = spdx
    problems = _mutated(inventory, relicense)
    assert any(p.startswith("Lizenz nicht zulässig: pypi requests") for p in problems), problems


def test_missing_license_text_is_reported(inventory):
    def strip(data, _texts):
        _component((data, None), "pypi", "starlette")["texts"] = []
    assert any(p.startswith("Lizenztext fehlt: pypi starlette") for p in _mutated(inventory, strip))


def test_unreviewed_copyleft_text_is_reported(inventory):
    def poison(data, texts):
        ref = _component((data, None), "pypi", "idna")["texts"][0]
        text = texts[ref["id"]] + "\nThis wheel bundles libfoo under the GNU General Public License.\n"
        ref["id"] = gen.text_id(text)
        texts[ref["id"]] = text
    assert any("erwähnt (L)GPL ohne geprüfte Einordnung: pypi idna" in p for p in _mutated(inventory, poison))


def test_lgpl_library_bundled_in_windows_wheel_is_reported(inventory):
    """numpy/scipy: libquadmath (LGPL) ist nur im Linux-Paket als eigene Datei zulaessig."""
    numpy = _component(inventory, "pypi", "numpy")
    linux = next(r for r in numpy["texts"] if r["targets"] == ["linux"] and r["path"].endswith("LICENSE.txt"))
    libs = {lib["name"]: lib["license"] for lib in gen.bundled_libraries(inventory[1][linux["id"]])}
    assert libs["libquadmath"] == "LGPL-2.1-or-later"
    assert libs["GCC runtime library"] == "GPL-3.0-or-later WITH GCC-exception-3.1"

    def move_to_windows(data, _texts):
        for ref in _component((data, None), "pypi", "numpy")["texts"]:
            if ref["id"] == linux["id"]:
                ref["targets"] = ["linux", "windows"]
    problems = _mutated(inventory, move_to_windows)
    assert any("LGPL-Bibliothek im Windows-Paket" in p and "libquadmath" in p for p in problems), problems

    def gpl_without_exception(data, texts):
        for ref in _component((data, None), "pypi", "numpy")["texts"]:
            if ref["id"] == linux["id"]:
                text = texts[ref["id"]].replace("GPL-3.0-or-later WITH GCC-exception-3.1", "GPL-3.0-or-later")
                ref["id"] = gen.text_id(text)
                texts[ref["id"]] = text
    problems = _mutated(inventory, gpl_without_exception)
    assert any("mitgelieferte Bibliothek nicht zulässig" in p and "GCC runtime library" in p for p in problems)


def test_license_text_identification_does_not_guess():
    assert gen.identify_license_text("Some words without any license.") is None
    mit = next(t for t in gen.load_inventory()[1].values() if "Permission is hereby granted, free of charge" in t
               and "Redistribution" not in t and "Apache" not in t)
    assert gen.identify_license_text(mit) == "MIT"
    # Zwei Lizenzen in einem Text: keine eindeutige Aussage.
    assert gen.identify_license_text(mit + "\nGNU GENERAL PUBLIC LICENSE\nVersion 2, June 1991\n") is None


def test_notices_are_deterministic_and_carry_full_texts(inventory):
    first = gen.render(*inventory)
    assert first == gen.render(*inventory)
    assert first == (BACKEND / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "\r" not in first
    for needle in ("GNU LESSER GENERAL PUBLIC LICENSE", "Apache License", "Mozilla Public License",
                   "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2", "SIL OPEN FONT LICENSE",
                   "Bootloader Exception", "LICENSES.chromium.html", "resources/backend/lgpl"):
        assert needle in first, needle
    # Jeder referenzierte Lizenztext steht im Anhang.
    for anchor in set(re.findall(r"Anhang (T-[0-9a-f]{12})", first)):
        assert f"### {anchor}\n" in first, anchor


# --- Auslieferung: EXE, Installer, Server-Image -------------------------------------
def test_notices_ship_in_exe_installer_and_container():
    build = (DESKTOP / "scripts" / "build-backend.js").read_text(encoding="utf-8")
    assert "runNoticesTool(['check'])" in build, "Build muss ohne aktuelle Hinweisdatei abbrechen"
    assert "'THIRD_PARTY_NOTICES.md;.'" in build, "Hinweisdatei muss in die EXE (--add-data)"
    assert "path.join(bundleBackendDir, 'THIRD_PARTY_NOTICES.md')" in build, "Hinweisdatei neben die EXE"
    package = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
    extra = package["build"]["extraResources"]
    assert {"from": "bundle/backend", "to": "backend", "filter": ["**/*"]} in extra, "Installer nimmt bundle/backend ganz mit"
    dockerfile = (BACKEND / "container" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY ares-backend/ /app/ares-backend/" in dockerfile
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "!ares-backend/" in ignore
    assert not any(line.strip().lower() in ("**/*.md", "*.md", "ares-backend/*.md", "ares-backend/third_party_notices.md")
                   for line in ignore), "Hinweisdatei darf nicht aus dem Build-Kontext fallen"
    smoke = (ROOT / "scripts" / "packaging_smoke.py").read_text(encoding="utf-8")
    assert "check_third_party_notices_unpacked(unpacked_dir)" in smoke
    assert "LICENSES.chromium.html" in smoke and "LGPL-Paket in der EXE eingebettet" in smoke


# --- LGPL: ersetzbare Dateien neben der EXE ------------------------------------------
def test_lgpl_packages_are_excluded_from_the_onefile_exe():
    build = (DESKTOP / "scripts" / "build-backend.js").read_text(encoding="utf-8")
    assert "'lgpl-export'" in build and "path.join(bundleBackendDir, 'lgpl')" in build
    assert "pyInstallerArgs.push('--exclude-module', mod)" in build
    assert "'--runtime-hook',\n  'packaging_lgpl_rthook.py'," in build
    assert "'ares_lgpl_dependencies'," in build
    # Der Export muss vor dem PyInstaller-Lauf stehen.
    assert build.index("'lgpl-export'") < build.index("run('pyinstaller'")


def test_rthook_serves_exactly_the_lgpl_packages(inventory):
    lgpl = gen.lgpl_python_components(inventory[0])
    assert [c["name"] for c in lgpl] == ["frozendict", "psycopg", "psycopg-binary"]
    assert gen.rthook_top_level() == rthook.LGPL_TOP_LEVEL
    import packaging_selftest
    assert packaging_selftest.LGPL_EXTERNAL_MODULES == rthook.LGPL_TOP_LEVEL
    assert sorted(packaging_selftest.LGPL_EXTERNAL_DISTRIBUTIONS) == sorted(c["name"] for c in lgpl)
    smoke = (ROOT / "scripts" / "packaging_smoke.py").read_text(encoding="utf-8")
    assert "LGPL_EXTERNAL_PACKAGES = ('frozendict', 'psycopg', 'psycopg_binary')" in smoke
    # Importnamen aus den installierten Paketen (gleiche Version wie die Lockdatei).
    names = set()
    for component in lgpl:
        dist = metadata.distribution(component["name"])
        assert dist.version == component["version"], f"{component['name']}: Umgebung weicht von der Lockdatei ab"
        names.update(gen.lgpl_import_names(dist))
    assert names == set(rthook.LGPL_TOP_LEVEL)


def test_rthook_finder_is_limited_to_the_folder_and_the_allowed_names(tmp_path):
    exe_dir = tmp_path / "backend"
    lgpl = exe_dir / "lgpl"
    (lgpl / "psycopg").mkdir(parents=True)
    (lgpl / "psycopg" / "__init__.py").write_text("ORIGIN = 'ersetzt'\n", encoding="utf-8")
    (lgpl / "boese.py").write_text("raise RuntimeError('darf nie geladen werden')\n", encoding="utf-8")
    (lgpl / "json.py").write_text("raise RuntimeError('darf nie geladen werden')\n", encoding="utf-8")
    info = lgpl / "psycopg-9.9.9.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: psycopg\nVersion: 9.9.9\n", encoding="utf-8")
    other = lgpl / "requests-9.9.9.dist-info"
    other.mkdir()
    (other / "METADATA").write_text("Metadata-Version: 2.1\nName: requests\nVersion: 9.9.9\n", encoding="utf-8")

    meta_path: list = []
    finder = rthook.install(executable=str(exe_dir / "ares-api.exe"), meta_path=meta_path)
    assert meta_path == [finder] and finder.directory == str(lgpl)
    spec = finder.find_spec("psycopg")
    assert spec is not None and Path(spec.origin) == lgpl / "psycopg" / "__init__.py"
    assert finder.find_spec("boese") is None and finder.find_spec("json") is None
    assert finder.find_spec("psycopg_pool") is None

    from importlib.metadata import DistributionFinder
    found = list(finder.find_distributions(DistributionFinder.Context(name="psycopg")))
    assert [d.version for d in found] == ["9.9.9"]
    assert list(finder.find_distributions(DistributionFinder.Context(name="requests"))) == []
    # Ohne Ordner haengt sich nichts ein.
    assert rthook.install(executable=str(tmp_path / "leer" / "ares-api.exe"), meta_path=[]) is None


def test_selftest_detects_lgpl_modules_that_do_not_come_from_the_folder(tmp_path):
    """In der Quellumgebung kommen die Pakete aus site-packages -- genau das muss der
    Selbsttest der gepackten EXE als Befund melden (dort: eingebettet statt ersetzbar)."""
    import packaging_selftest
    problems = packaging_selftest.check_lgpl_external(executable=str(tmp_path / "ares-api.exe"))
    for name in ("frozendict", "psycopg"):
        assert name in problems, problems


def test_lgpl_export_copies_packages_readme_and_licenses(tmp_path, inventory):
    result = gen.lgpl_export(tmp_path / "lgpl", tmp_path / "hook")
    assert result["excluded_modules"] == sorted(rthook.LGPL_TOP_LEVEL)
    for name in rthook.LGPL_TOP_LEVEL:
        assert (tmp_path / "lgpl" / name / "__init__.py").is_file(), name
    assert not list((tmp_path / "lgpl").rglob("*.pyc"))
    readme = (tmp_path / "lgpl" / "LIESMICH.txt").read_text(encoding="utf-8")
    for component in gen.lgpl_python_components(inventory[0]):
        assert f"{component['name']} {component['version']}" in readme and component["url"] in readme
        assert list((tmp_path / "lgpl").glob(f"{component['name'].replace('-', '_')}-*.dist-info/METADATA"))
    assert "ersetzen" in readme and "ue" not in re.findall(r"\b\w*(?:fuer|ueber|geaendert)\w*\b", readme)
    licenses = {p.name for p in (tmp_path / "lgpl" / "LIZENZEN").iterdir()}
    assert "GPL-3.0.txt" in licenses and any(n.startswith("psycopg-") for n in licenses)
    shim = (tmp_path / "hook" / "ares_lgpl_dependencies.py").read_text(encoding="utf-8")
    compile(shim, "ares_lgpl_dependencies.py", "exec")
    assert "import typing_extensions" in shim or "import typing" in shim
    for own in rthook.LGPL_TOP_LEVEL:
        assert not re.search(rf"^\s+import {own}(\.|$)", shim, re.M), f"{own} darf nicht wieder eingebettet werden"


# --- Kursquelle: Nutzungsrecht sichtbar, Verhalten unveraendert ----------------------
def test_default_price_source_is_flagged_without_commercial_license():
    from config import Settings
    from services.market_data import admin

    defaults = Settings.model_fields
    primary = defaults["price_refresh_primary_provider"].default
    info = admin.describe_source_licensing(defaults["market_data_providers"].default, primary,
                                           defaults["price_refresh_fallback_provider"].default)
    assert info["default_source"] == primary == "yfinance"
    assert info["default_source_usage_right"] == "NOT_LICENSED_COMMERCIAL"
    assert info["commercial_use_cleared"] is False and info["owner_decision_required"] is True
    assert "pausiert" in info["headline_paused"] and "kein Nutzungsrecht" in info["headline_paused"]
    assert "kein Nutzungsrecht" in info["headline_active"] and "kein Nutzungsrecht" in info["headline"]
    actions = " ".join(info["required_actions"])
    for needle in ("lizenzierte Kursquelle", "PRICE_REFRESH_PRIMARY_PROVIDER", "MARKET_DATA_PROVIDERS",
                   "Zugangsschlüssel", "Desktop-Installation", "Manifest freigeben"):
        assert needle in actions, needle
    assert [s["name"] for s in info["sources"]][:2] == ["yfinance", "stooq"]
    assert info["sources"][0]["role"] == "Standardquelle"
    # Die genannten Betriebswerte existieren wirklich.
    assert "price_refresh_primary_provider" in defaults and "market_data_providers" in defaults


def test_own_contract_source_is_not_flagged():
    from services.market_data import admin

    info = admin.describe_source_licensing("twelvedata", "twelvedata", "")
    assert info["commercial_use_cleared"] is True and info["required_actions"] == []
    assert info["owner_decision_required"] is False
    unknown = admin.describe_source_licensing("neuequelle", "neuequelle", "")
    assert unknown["commercial_use_cleared"] is False, "unbekannte Quelle gilt nie als geklärt"


def test_default_source_stays_paused_until_release():
    """K-16 aendert das Abrufverhalten nicht: Standardquelle unveraendert, Abruf an die Freigabe gebunden."""
    from config import Settings
    from services import dsg_governance

    assert Settings.model_fields["price_refresh_primary_provider"].default == "yfinance"
    assert "pausiert" in " ".join(dsg_governance.plain_summary(
        [{"channel_id": "market_data.yfinance", "class": "market_data", "reason_code": "EGRESS_MANIFEST_MISSING",
          "change": "unapproved"}]))
    provider = (BACKEND / "services" / "market_data" / "providers" / "yfinance_provider.py").read_text(encoding="utf-8")
    assert "verbietet kommerzielle Nutzung" in provider, "Grundlage des Hinweises (Code-Kommentar) fehlt"


def test_admin_panel_shows_the_licensing_notice():
    js = (DESKTOP / "frontend" / "privacy-governance.js").read_text(encoding="utf-8")
    assert "function renderSourceLicensing(status, egress)" in js
    assert "document.getElementById('sec-market-data')" in js and "'admin-mdata-licensing'" in js
    assert "window.renderMarketDataStatus = wrapped" in js and "hookMarketDataLicensing();" in js
    assert "info.headline_paused" in js and "NOT_UPDATED_EGRESS_BLOCKED" in js
    body = js[js.index("function renderSourceLicensing"):js.index("function hookMarketDataLicensing")]
    assert "innerHTML" not in body and "insertAdjacentHTML" not in body, "nur textContent/createElement"
    html = (DESKTOP / "frontend" / "ares.html").read_text(encoding="utf-8")
    assert 'id="sec-market-data"' in html
    assert html.index("ares-main-12.js") < html.index("privacy-governance.js"), "Hook braucht die geladene Funktion"
