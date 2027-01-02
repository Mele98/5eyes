"""K-16, Codex H-287 (17.12.): Liefernachweis der nativen Bibliotheken.

Befund: Die Hinweisdatei deckte die Python-Pakete ab, nicht aber die nativen
Bibliotheken, die Binaerpakete zusaetzlich mitbringen (Ordner ``*.libs``). Fuer das
Server-Image fehlten Lizenztexte, ohne dass eine Pruefung rot wurde.

Der Test ist rot, wenn
- eine native Datei (.pyd/.dll/.exe bzw. .so) eines per Hash gebundenen Wheels nicht
  erfasst oder keiner Bibliothek samt Lizenz und mitgeliefertem Text zugeordnet ist,
- ein zugeordneter Text nicht wirklich mitgeliefert wird (Merkmal fehlt),
- die Liste der offenen Beilagen waechst, schrumpft oder den Desktop beruehrt,
- das Server-Image eine native Datei enthaelt, die nicht mit Pfad und Pruefsumme im
  Nachweis steht (Release gesperrt: RELEASE_NATIVE_LICENSE_MISSING),
- die Desktop-EXE eine native Datei ohne Herkunftsnachweis enthaelt oder das
  Lizenzdokument der Python-Laufzeit nicht neben der EXE liegt.
Lizenztexte werden nie erfunden: Texte stammen aus dem Artefakt, aus dem Repo-Anhang
oder liegen als Datei der Laufzeit bzw. des Basis-Images in der Auslieferung.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gen = _load("k16n_generate_third_party_notices", ROOT / "scripts" / "generate_third_party_notices.py")
import container_release as cr  # noqa: E402

SITE = "opt/venv/lib/python3.12/site-packages"
# Die elf Dateien des Linux-Pakets psycopg-binary ohne mitgelieferten Lizenztext (Auflage R-3).
OPEN_SERVER_FILES = {
    "libcom_err-2abe824b.so.2.1", "libcom_err-55c5739a.so.3.0", "libcrypt-bc2db45e.so.1",
    "libgssapi_krb5-923083ce.so.2.2", "libk5crypto-459efceb.so.3.1", "libkeyutils-dfe70bd6.so.1.5",
    "libkrb5-f18b4d11.so.3.3", "libkrb5support-93fbab13.so.0.1", "liblber-7b3e3cc5.so.2.0.200",
    "libldap-fb847fea.so.2.0.200", "libsasl2-84219a89.so.3.0.0",
}


@pytest.fixture(scope="module")
def state():
    inventory, texts = gen.load_inventory()
    native, attribution = gen.load_native()
    return inventory, texts, native, attribution


@pytest.fixture(scope="module")
def rows(state):
    return gen.attribute_native(*state)[0]


def _problems(state, mutate) -> list[str]:
    inventory, texts, native, attribution = (copy.deepcopy(part) for part in state)
    mutate(inventory, texts, native, attribution)
    return gen.attribute_native(inventory, texts, native, attribution)[1]


def _rule(attribution, package: str, target: str, needle: str) -> dict:
    return next(r for r in attribution["rules"] if r["package"] == package and r["target"] == target and needle in r["match"])


# --- Nachweis ist vollstaendig -----------------------------------------------------
def test_every_native_file_of_every_bound_artifact_is_attributed(state, rows):
    assert gen.attribute_native(*state)[1] == []
    assert gen.check_native(state[0], state[1]) == []
    wheels = {(a["filename"], a["sha256"]) for c in state[0]["components"] if c["ecosystem"] == "pypi"
              for a in c["artifacts"] if a["filename"].endswith(".whl")}
    scanned = {(a["filename"], a["sha256"]) for a in state[2]["artifacts"]}
    assert wheels <= scanned
    # Jedes weitere erfasste Wheel ist in einer Lockdatei per Hash gebunden (pip darf es waehlen).
    locked = gen.shipped_python()
    assert all(a["sha256"] in locked[a["name"]]["hashes"] for a in state[2]["artifacts"])
    variants = {a["filename"] for a in state[2]["artifacts"] if a["name"] == "bcrypt" and a["target"] == "linux"}
    assert len(variants) >= 2, "alle gebundenen Linux-Wheels muessen erfasst sein (Image waehlt nach glibc)"
    assert len(rows) == sum(len(a["files"]) for a in state[2]["artifacts"]) >= 400, "still leere Pruefung"
    for row in rows:
        assert re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) and row["version"] and row["library"] and row["license"]
        assert row["origin"] and row["text"] and row["status"] in ("ok", "open"), row
    for target, suffix in (("windows", (".pyd", ".dll", ".exe")), ("linux", ".so")):
        paths = [row["path"] for row in rows if row["target"] == target]
        assert len(paths) >= 150 and all(suffix if isinstance(suffix, str) else p.lower().endswith(suffix) for p in paths)
        assert all(".so" in p for p in paths) if target == "linux" else True


def test_foreign_libraries_are_never_covered_by_the_package_license_alone(rows):
    """Alles im Ordner ``*.libs`` ist eine fremde Bibliothek mit eigener Zuordnung."""
    vendored = [row for row in rows if ".libs/" in row["path"]]
    assert len(vendored) >= 40
    assert all(row["kind"] == "bundled" for row in vendored)
    libraries = {row["library"] for row in vendored}
    assert {"OpenSSL 3", "libpq (PostgreSQL-Clientbibliothek)", "FreeType", "Zstandard"} <= libraries


def test_open_items_are_exactly_the_known_server_files(rows):
    pending = gen.open_native(rows)
    assert {Path(row["path"]).name for row in pending} == OPEN_SERVER_FILES
    assert {(row["package"], row["target"]) for row in pending} == {("psycopg-binary", "linux")}
    assert not [row for row in rows if row["target"] == "windows" and row["status"] != "ok"], \
        "Desktop-Auslieferung darf keine offene Lizenzbeilage haben"


def test_open_items_are_named_in_notices_and_owner_register(rows):
    notices = (BACKEND / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    register = (ROOT / "docs" / "compliance" / "drittlizenzen-und-lgpl.md").read_text(encoding="utf-8")
    section = notices.split("### 5.3 Offene Lizenzbeilagen", 1)[1].split("## 6. Anhang", 1)[0]
    assert "darf das Server-Image nicht an Dritte weitergegeben werden" in section
    for name in OPEN_SERVER_FILES:
        assert f"psycopg_binary.libs/{name}" in section, name
        assert name.split("-", 1)[0] in register, name
    assert "## 5. Native Bibliotheken in Binärpaketen" in notices
    for row in rows:
        if row["kind"] == "bundled" and row["delivered"]:
            assert f"`{row['path']}`" in notices, row["path"]


# --- Gegenproben: jede fehlende Zuordnung ist rot -----------------------------------
def test_removed_attribution_is_reported(state):
    def drop(_i, _t, _n, attribution):
        attribution["rules"].remove(_rule(attribution, "pillow", "linux", "libzstd"))
    problems = _problems(state, drop)
    assert any(p.startswith("native Datei ohne Zuordnung zu Bibliothek und Lizenztext: pillow") and "libzstd" in p
               for p in problems), problems


def test_new_native_file_in_a_wheel_is_reported(state):
    def implant(_i, _t, native, _a):
        artifact = next(a for a in native["artifacts"] if a["name"] == "psycopg-binary" and a["target"] == "linux")
        artifact["files"].append({"path": "psycopg_binary.libs/libneu-0000.so.1", "sha256": "0" * 64})
    assert any("ohne Zuordnung" in p and "libneu-0000.so.1" in p for p in _problems(state, implant))


def test_text_reference_must_be_delivered(state):
    def bend(_i, _t, _n, attribution):
        _rule(attribution, "pillow", "linux", "libzstd")["text"]["markers"] = [r"^----\n\nGIBT_ES_NICHT\n"]
    assert any(p.startswith("Lizenztext nicht im Paket belegt") and "libzstd" in p for p in _problems(state, bend))

    def strip(inventory, _t, _n, _a):
        next(c for c in inventory["components"] if c["name"] == "pillow")["texts"] = []
    problems = _problems(state, strip)
    assert any(p.startswith("Lizenztext nicht im Paket belegt") for p in problems)
    assert any(p.startswith("native Datei ohne Lizenztext des Pakets: pillow") for p in problems)

    def other_file(_i, _t, _n, attribution):
        _rule(attribution, "psycopg-binary", "linux", "libpq")["text"]["file"] = "gibt-es-nicht.txt"
    assert any("wird nicht mitgeliefert" in p for p in _problems(state, other_file))


def test_open_item_is_not_allowed_for_the_desktop_and_needs_a_reason(state):
    def open_windows(_i, _t, _n, attribution):
        _rule(attribution, "psycopg-binary", "windows", "libpq")["text"] = {"kind": "open", "reason": "kein Text"}
    assert any("nur im Server-Image als Auflage zulässig" in p for p in _problems(state, open_windows))

    def no_reason(_i, _t, _n, attribution):
        _rule(attribution, "psycopg-binary", "linux", "libsasl2")["text"] = {"kind": "open", "reason": " "}
    assert any("offene Beilage ohne Begründung" in p for p in _problems(state, no_reason))


def test_stale_rule_double_match_and_unscanned_artifact_are_reported(state):
    def stale(_i, _t, _n, attribution):
        attribution["rules"].append({**_rule(attribution, "pillow", "linux", "libzstd"), "match": r"pillow\.libs/weg\.so"})
    assert any(p.startswith("Regel ohne Datei (veraltet)") for p in _problems(state, stale))

    def double(_i, _t, _n, attribution):
        attribution["rules"].append(dict(_rule(attribution, "pillow", "linux", "libzstd")))
    assert any(p.startswith("native Datei mehrfach zugeordnet") for p in _problems(state, double))

    def unscanned(_i, _t, native, _a):
        native["artifacts"] = [a for a in native["artifacts"] if a["name"] != "numpy"]
    assert any(p.startswith("native Dateien nicht erfasst: numpy") for p in _problems(state, unscanned))

    def unbound(_i, _t, native, _a):
        native["artifacts"].append({"name": "numpy", "version": "2.5.2", "target": "linux", "sha256": "5" * 64,
                                    "filename": "numpy-2.5.2-cp312-cp312-manylinux_2_99_x86_64.whl", "files": []})
    assert any(p.startswith("native Dateien eines nicht per Hash gebundenen Artefakts: numpy") for p in _problems(state, unbound))


# --- tatsaechlich Ausgeliefertes gegen den Nachweis ---------------------------------
def test_delivered_files_are_matched_by_path_and_checksum(rows):
    known = next(r for r in rows if r["target"] == "linux" and r["path"].startswith("pillow.libs/libzstd"))
    pending = next(r for r in rows if r["target"] == "linux" and r["status"] == "open")
    assert gen.verify_delivered_native([(known["path"], known["sha256"])], "linux", rows) == ([], [])
    assert gen.verify_delivered_native([(pending["path"], pending["sha256"])], "linux", rows) == ([], [pending["path"]])
    problems, _ = gen.verify_delivered_native([("fremd/libimplant.so", "1" * 64)], "linux", rows)
    assert problems == ["native Datei nicht im Liefernachweis: fremd/libimplant.so"]
    problems, _ = gen.verify_delivered_native([(known["path"], "2" * 64)], "linux", rows)
    assert problems == [f"native Datei weicht vom per Hash gebundenen Artefakt ab: {known['path']}"]
    # Linux unterscheidet Gross-/Kleinschreibung, Windows nicht.
    assert gen.verify_delivered_native([(known["path"].upper(), known["sha256"])], "linux", rows)[0]
    dll = next(r for r in rows if r["target"] == "windows" and r["path"].endswith(".dll"))
    assert gen.verify_delivered_native([(dll["path"].upper(), dll["sha256"])], "windows", rows) == ([], [])


def _tree(rows, *, extra=(), drop=(), notices: bytes | None = None) -> dict:
    linux = [r for r in rows if r["target"] == "linux" and r["delivered"]]
    tree = {f"{SITE}/{r['path']}": cr.Entry("file", r["sha256"]) for r in linux}
    tree["usr/share/common-licenses/LGPL-2.1"] = cr.Entry("file")
    data = gen.NOTICES.read_bytes() if notices is None else notices
    tree[cr.NOTICES_IN_IMAGE] = cr.Entry("file", hashlib.sha256(data).hexdigest())
    tree.update(dict(extra))
    for path in drop:
        del tree[path]
    return tree


def test_server_image_matches_the_evidence(rows):
    gaps, pending = cr._native_license_state(_tree(rows), SITE)
    assert gaps == []
    assert {Path(p).name for p in pending} == OPEN_SERVER_FILES


@pytest.mark.parametrize("case, expected", [
    ("implant", "native Datei nicht im Liefernachweis: fremd/libimplant.so.1"),
    ("patched", "native Datei weicht vom per Hash gebundenen Artefakt ab: pillow.libs/"),
    ("no_lgpl_text", "Lizenztext fehlt im Image: /usr/share/common-licenses/LGPL-2.1"),
    ("no_notices", "Hinweisdatei fehlt im Image: /app/ares-backend/THIRD_PARTY_NOTICES.md"),
    ("old_notices", "Hinweisdatei im Image weicht vom Quellstand ab"),
])
def test_server_image_gaps_are_found(rows, case, expected):
    zstd = next(r["path"] for r in rows if r["target"] == "linux" and r["path"].startswith("pillow.libs/libzstd"))
    tree = {
        "implant": lambda: _tree(rows, extra=[(f"{SITE}/fremd/libimplant.so.1", cr.Entry("file", "3" * 64))]),
        "patched": lambda: _tree(rows, extra=[(f"{SITE}/{zstd}", cr.Entry("file", "4" * 64))]),
        "no_lgpl_text": lambda: _tree(rows, drop=["usr/share/common-licenses/LGPL-2.1"]),
        "no_notices": lambda: _tree(rows, drop=[cr.NOTICES_IN_IMAGE]),
        "old_notices": lambda: _tree(rows, notices=b"alt"),
    }[case]()
    gaps, _pending = cr._native_license_state(tree, SITE)
    assert any(gap.startswith(expected) for gap in gaps), gaps


@pytest.mark.parametrize("change", ["gap", "unchecked", "open_unchecked"])
def test_release_is_blocked_without_native_license_evidence(change):
    from tests.test_h226_b9b_container_release import DIGEST, _blocked, _inventory, _statements

    inventory = _inventory(DIGEST)
    assert _statements(inventory=inventory)  # Positivkontrolle: mit leerem Befund entsteht die Bescheinigung
    if change == "gap":
        inventory["native_license_gaps"] = ["native Datei nicht im Liefernachweis: fremd/libimplant.so.1"]
    elif change == "unchecked":
        del inventory["native_license_gaps"]
    else:
        del inventory["native_license_open"]
    _blocked("RELEASE_NATIVE_LICENSE_MISSING", lambda: _statements(inventory=inventory))


# --- Desktop: EXE und Ordner lgpl --------------------------------------------------
@pytest.fixture(scope="module")
def smoke():
    return _load("k16n_packaging_smoke", ROOT / "scripts" / "packaging_smoke.py")


def _desktop(tmp_path, smoke, *, license_text="Python\nMicrosoft Distributable Code\n", copy_license=True):
    runtime = tmp_path / "python"
    (runtime / "DLLs").mkdir(parents=True)
    (runtime / "python312.dll").write_bytes(b"laufzeit")
    (runtime / "vcruntime140.dll").write_bytes(b"crt")
    (runtime / "DLLs" / "_ssl.pyd").write_bytes(b"ssl")
    (runtime / "LICENSE.txt").write_text(license_text, encoding="utf-8")
    bundle = tmp_path / "bundle"
    (bundle / "lgpl").mkdir(parents=True)
    if copy_license:
        (bundle / smoke.PYTHON_RUNTIME_LICENSE_NAME).write_bytes((runtime / "LICENSE.txt").read_bytes())
    natives = {"python312.dll": b"laufzeit", "VCRUNTIME140.dll": b"crt", "_ssl.pyd": b"ssl"}
    return runtime, bundle, natives


def _findings(smoke, runtime, bundle, natives):
    return smoke.native_license_findings(natives, bundle / "lgpl", runtime, bundle / smoke.PYTHON_RUNTIME_LICENSE_NAME,
                                         system_dirs=[runtime.parent / "System32"])


def test_desktop_runtime_files_need_origin_and_runtime_license(tmp_path, smoke):
    assert smoke.PYTHON_RUNTIME_LICENSE_NAME == gen.RUNTIME_LICENSE_NAME
    runtime, bundle, natives = _desktop(tmp_path, smoke)
    problems, summary = _findings(smoke, runtime, bundle, natives)
    assert problems == [] and summary == {"exe_wheel": 0, "exe_runtime": 3, "exe_windows_crt": 0, "lgpl": 0}
    problems, _ = _findings(smoke, runtime, bundle, {**natives, "fremd.dll": b"?"})
    assert problems == ["native Datei ohne Herkunftsnachweis (weder gebundenes Wheel noch Python-Laufzeit des Builds): fremd.dll"]
    problems, _ = _findings(smoke, runtime, bundle, {**natives, "_ssl.pyd": b"anderes Binary"})
    assert len(problems) == 1 and "_ssl.pyd" in problems[0]


def test_desktop_windows_c_runtime_needs_a_byte_identical_system_file(tmp_path, smoke):
    """Die C-Laufzeit von Microsoft kommt aus dem Windows des Build-Rechners: nur mit
    byte-gleicher Systemdatei und nur fuer die bekannten Dateinamen."""
    runtime, bundle, natives = _desktop(tmp_path, smoke)
    system = tmp_path / "System32"
    system.mkdir()
    name = "api-ms-win-crt-runtime-l1-1-0.dll"
    (system / name).write_bytes(b"ucrt")
    (system / "fremd.dll").write_bytes(b"?")
    problems, summary = _findings(smoke, runtime, bundle, {**natives, name: b"ucrt"})
    assert problems == [] and summary["exe_windows_crt"] == 1 and summary["exe_runtime"] == 3
    assert summary["windows_crt_origins"] == [str(system)]
    assert len(_findings(smoke, runtime, bundle, {**natives, name: b"anderes Binary"})[0]) == 1
    assert len(_findings(smoke, runtime, bundle, {**natives, "fremd.dll": b"?"})[0]) == 1
    (runtime / "LICENSE.txt").write_text("Python\n", encoding="utf-8")
    (bundle / smoke.PYTHON_RUNTIME_LICENSE_NAME).write_text("Python\n", encoding="utf-8")
    problems, _ = _findings(smoke, runtime, bundle, {"python312.dll": b"laufzeit", name: b"ucrt"})
    assert problems == ["LICENSE.python.txt: Abschnitt «Microsoft Distributable Code» fehlt."]


def test_desktop_wheel_files_are_checked_by_checksum_and_folder_lgpl(tmp_path, smoke, rows):
    runtime, bundle, natives = _desktop(tmp_path, smoke)
    msvcp = next(r for r in rows if r["target"] == "windows" and "msvcp140" in r["path"])
    assert msvcp["text_kind"] == "python-runtime"
    problems, _ = _findings(smoke, runtime, bundle, {**natives, msvcp["path"]: b"nicht das gebundene Binary"})
    assert problems == [f"native Datei weicht vom per Hash gebundenen Artefakt ab: {msvcp['path']}"]
    implant = bundle / "lgpl" / "psycopg_binary.libs" / "libfremd.dll"
    implant.parent.mkdir(parents=True)
    implant.write_bytes(b"?")
    problems, summary = _findings(smoke, runtime, bundle, natives)
    assert summary["lgpl"] == 1
    assert problems == ["native Datei nicht im Liefernachweis: psycopg_binary.libs/libfremd.dll"]


def test_desktop_runtime_license_must_be_the_unchanged_document_of_the_build(tmp_path, smoke):
    runtime, bundle, natives = _desktop(tmp_path, smoke, copy_license=False)
    assert any("fehlt neben der EXE" in p for p in _findings(smoke, runtime, bundle, natives)[0])
    (bundle / smoke.PYTHON_RUNTIME_LICENSE_NAME).write_text("selbst geschrieben\nMicrosoft Distributable Code\n", encoding="utf-8")
    assert any("ist nicht das Lizenzdokument der Python-Laufzeit des Builds" in p
               for p in _findings(smoke, runtime, bundle, natives)[0])
    other = tmp_path / "ohne"
    other.mkdir()
    runtime, bundle, natives = _desktop(other, smoke, license_text="Python\n")
    assert any("Abschnitt «Microsoft Distributable Code» fehlt" in p for p in _findings(smoke, runtime, bundle, natives)[0])


def test_runtime_license_is_copied_from_the_installed_runtime_never_written(tmp_path, monkeypatch):
    source = tmp_path / "LICENSE.txt"
    monkeypatch.setattr(gen, "runtime_license_source", lambda: source)
    with pytest.raises(SystemExit):
        gen.export_runtime_license(tmp_path / "ziel")
    source.write_bytes(b"A. HISTORY OF THE SOFTWARE\r\nMicrosoft Distributable Code\r\n")
    result = gen.export_runtime_license(tmp_path / "ziel")
    copied = (tmp_path / "ziel" / gen.RUNTIME_LICENSE_NAME).read_bytes()
    assert copied == source.read_bytes() and result["sha256"] == hashlib.sha256(copied).hexdigest()
    monkeypatch.setattr(sys, "platform", "win32")
    source.write_bytes(b"ohne den Abschnitt\n")
    with pytest.raises(SystemExit):
        gen.export_runtime_license(tmp_path / "ziel2")


def test_build_smoke_and_release_use_the_evidence():
    build = (ROOT / "ares-desktop" / "scripts" / "build-backend.js").read_text(encoding="utf-8")
    assert "runNoticesTool(['runtime-license', '--dest', bundleBackendDir])" in build
    smoke_source = (ROOT / "scripts" / "packaging_smoke.py").read_text(encoding="utf-8")
    assert "check_native_license_evidence(exe," in smoke_source
    release = (ROOT / "scripts" / "container_release.py").read_text(encoding="utf-8")
    assert '"native_license_gaps": native_gaps' in release and "RELEASE_NATIVE_LICENSE_MISSING" in release


def test_check_and_build_gate_include_the_native_evidence(state, monkeypatch):
    """``check`` (CI und Desktop-Build) wird rot, sobald eine Zuordnung fehlt."""
    inventory, texts, native, attribution = state
    assert gen.check(inventory, texts) == []
    broken = copy.deepcopy(attribution)
    broken["rules"].remove(_rule(broken, "psycopg-binary", "linux", "libsasl2"))
    monkeypatch.setattr(gen, "load_native", lambda: (native, broken))
    problems = gen.check(inventory, texts)
    assert any("ohne Zuordnung" in p and "libsasl2" in p for p in problems), problems
    monkeypatch.setattr(gen, "load_native", lambda: (_ for _ in ()).throw(FileNotFoundError("weg")))
    assert any(p.startswith("Liefernachweis nativer Dateien fehlt") for p in gen.check(inventory, texts))
