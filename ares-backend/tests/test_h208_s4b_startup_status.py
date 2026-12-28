"""S4b (H-208 / C-H207-06): typisierter Startstatus statt Rohcode "3".

* jeder Startfehler der gepackten Datenbank traegt einen typisierten Grund;
* ``write_startup_failure_status`` schreibt atomar genau das geschlossene,
  begrenzte JSON -- nie Pfad, Schluessel, Benutzername oder Traceback; nie
  ueber eine bestehende Datei, einen Symlink oder einen relativen Pfad;
* der Lifespan meldet nur einen Abbruch VOR der Betriebsbereitschaft;
* Backend-Liste, Shell-Pruefung (startup-status.js) und Shell-Texte
  (main.js::describeBackendExit) kennen dieselben Gruende;
* Ende-zu-Ende: das Backend schreibt, die echte Shell-Pruefung liest und
  zeigt die deutsche Meldung (node, kein Electron).

Nur Wegwerfordner (tmp_path); die App wird nie gestartet.
"""
from __future__ import annotations

import asyncio
import json
import sys
import re
import shutil
import sqlite3
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

import config
from config import (
    KekStoreError,
    PackagedDatabaseError,
    Settings,
    ensure_packaged_db_key,
    require_packaged_database,
    write_startup_failure_status,
)
from core.startup_status import (
    MAX_STARTUP_STATUS_BYTES,
    STARTUP_REASONS,
    STARTUP_STATUS_KEYS,
    STARTUP_STATUS_SCHEMA,
    build_startup_status,
    startup_reason_for,
)
from database import TenantDeploymentError
from tests.test_h187_exe_production_mode import FakeProtector, _cfg

REPO = Path(__file__).resolve().parents[2]
DESKTOP = REPO / "ares-desktop"
CID = "0123456789abcdef0123456789abcdef"
_DRIVE = "D:"  # Laufwerksangabe eines lokalen Pfads (darf nie im Status stehen)


def _reason(fn) -> str:
    with pytest.raises(PackagedDatabaseError) as excinfo:
        fn()
    return excinfo.value.startup_reason_code


# --- Typisierte Gruende der gepackten Datenbank ----------------------------------
def test_existing_unencrypted_database_without_key_store(tmp_path):
    cfg = _cfg(tmp_path)
    (tmp_path / "data").mkdir()
    sqlite3.connect(tmp_path / "data" / "ares.db").close()
    assert _reason(lambda: ensure_packaged_db_key(cfg, packaged=True, protector=FakeProtector(),
                                                  sqlcipher_available=True)) == \
        "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB"


def test_unreadable_or_foreign_key_store(tmp_path):
    cfg = _cfg(tmp_path)
    store = Path(cfg.db_key_file)
    store.parent.mkdir(parents=True)
    store.write_bytes(b"kein Ablageformat")
    assert _reason(lambda: ensure_packaged_db_key(cfg, packaged=True, protector=FakeProtector(),
                                                  sqlcipher_available=True)) == "PACKAGED_DB_KEY_STORE_UNREADABLE"

    class Locked(FakeProtector):
        def unprotect(self, blob, entropy):
            raise OSError("gesperrt")

    store.write_bytes(config.DB_KEY_STORE_MAGIC + b"x")
    assert _reason(lambda: ensure_packaged_db_key(cfg, packaged=True, protector=Locked(),
                                                  sqlcipher_available=True)) == "PACKAGED_DB_KEY_STORE_UNREADABLE"


@pytest.mark.parametrize("build, expected", [
    (lambda tmp: (Settings(app_env="development", db_path=str(tmp / "ares.db")), True),
     "PACKAGED_DB_KEY_LOCATION_MISSING"),
    (lambda tmp: (_cfg(tmp), False), "PACKAGED_DB_ENCRYPTION_UNAVAILABLE"),
    (lambda tmp: (_cfg(tmp, db_key="zu-kurz"), True), "PACKAGED_DB_KEY_INVALID"),
])
def test_other_packaged_database_reasons(tmp_path, build, expected):
    cfg, sqlcipher = build(tmp_path)
    assert _reason(lambda: ensure_packaged_db_key(cfg, packaged=True, protector=FakeProtector(),
                                                  sqlcipher_available=sqlcipher)) == expected


def test_key_conflict_and_lifespan_carry_the_reason(tmp_path):
    cfg = _cfg(tmp_path)
    ensure_packaged_db_key(cfg, packaged=True, protector=FakeProtector(), sqlcipher_available=True)
    other = _cfg(tmp_path, db_key="b" * 64)
    assert _reason(lambda: ensure_packaged_db_key(other, packaged=True, protector=FakeProtector(),
                                                  sqlcipher_available=True)) == "PACKAGED_DB_KEY_CONFLICT"
    state = {"outcome": None, "problem": "x", "reason_code": "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB"}
    assert _reason(lambda: require_packaged_database(cfg, packaged=True, state=state)) == \
        "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB"
    assert _reason(lambda: require_packaged_database(_cfg(tmp_path), packaged=True,
                                                     state={"outcome": None, "problem": None})) == \
        "PACKAGED_DB_UNENCRYPTED_REFUSED"


def test_reason_mapping_of_startup_exceptions():
    assert startup_reason_for(PackagedDatabaseError("x", "PACKAGED_DB_KEY_CONFLICT")) == "PACKAGED_DB_KEY_CONFLICT"
    assert startup_reason_for(KekStoreError("x")) == "TENANT_KEK_UNAVAILABLE"
    assert startup_reason_for(TenantDeploymentError("C", "m")) == "DEPLOYMENT_MODE_INVALID"
    assert startup_reason_for(RuntimeError("geheim C:/x")) == "BACKEND_STARTUP_FAILED"
    bad = RuntimeError("x")
    bad.startup_reason_code = "ERFUNDEN"
    assert startup_reason_for(bad) == "BACKEND_STARTUP_FAILED"


# --- Statusdatei --------------------------------------------------------------
def _settings(tmp_path, name="startup-x.json", cid=CID) -> Settings:
    return Settings(app_env="development", startup_status_file=str(tmp_path / name), startup_correlation_id=cid)


def test_status_file_is_closed_canonical_and_bounded(tmp_path):
    cfg = _settings(tmp_path)
    exc = PackagedDatabaseError("Die Datenbank " + _DRIVE + "\Daten\ares.db existiert ... Schluessel geheimwert",
                                "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB")
    assert write_startup_failure_status(cfg, exc) is True
    raw = (tmp_path / "startup-x.json").read_bytes()
    assert len(raw) <= MAX_STARTUP_STATUS_BYTES
    status = json.loads(raw)
    assert sorted(status) == list(STARTUP_STATUS_KEYS)
    assert status == build_startup_status(CID, "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB")
    assert raw == json.dumps(status, sort_keys=True, separators=(",", ":")).encode("ascii")
    text = raw.decode("ascii")
    for leak in ("Daten", "ares.db", "geheimwert", "Schluessel", "Traceback", str(tmp_path)):
        assert leak not in text
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")], "keine Temp-Reste"


@pytest.mark.parametrize("prepare", ["exists", "relative", "missing_dir", "bad_cid", "empty"])
def test_status_file_is_never_written_to_unsafe_targets(tmp_path, prepare):
    exc = RuntimeError("x")
    if prepare == "exists":
        (tmp_path / "startup-x.json").write_text("alt", encoding="ascii")
        cfg = _settings(tmp_path)
    elif prepare == "relative":
        cfg = Settings(app_env="development", startup_status_file="startup-x.json", startup_correlation_id=CID)
    elif prepare == "missing_dir":
        cfg = _settings(tmp_path / "fehlt")
    elif prepare == "bad_cid":
        cfg = _settings(tmp_path, cid="nicht-hex")
    else:
        cfg = Settings(app_env="development")
    assert write_startup_failure_status(cfg, exc) is False
    if prepare == "exists":
        assert (tmp_path / "startup-x.json").read_text(encoding="ascii") == "alt"


def _reparse_point(link, target_file) -> str:
    """POSIX: Datei-Symlink. Windows: Datei-Symlink, wenn erlaubt, sonst eine
    Junction auf einen Ordner (Reparse-Point ohne Sonderrechte). Nie ein Skip
    (H-210 Pflichtfix 5)."""
    try:
        link.symlink_to(target_file)
        return "file-symlink"
    except OSError:
        if sys.platform != "win32":
            raise
    import _winapi

    folder = target_file.parent / "junction-ziel"
    folder.mkdir()
    _winapi.CreateJunction(str(folder), str(link))
    return "junction"


def test_status_file_never_follows_a_reparse_point(tmp_path):
    target = tmp_path / "fremd.json"
    target.write_text("fremd", encoding="ascii")
    link = tmp_path / "startup-x.json"
    kind = _reparse_point(link, target)
    assert write_startup_failure_status(_settings(tmp_path), RuntimeError("x")) is False, kind
    assert target.read_text(encoding="ascii") == "fremd"
    if kind == "junction":
        assert list((tmp_path / "junction-ziel").iterdir()) == []  # nichts ins Ziel geschrieben


def test_correlation_id_is_never_logged_by_settings_repr():
    assert CID not in repr(Settings(app_env="development", startup_correlation_id=CID))


# --- Lifespan: nur Abbruch vor der Betriebsbereitschaft --------------------------
def _run_lifespan(main_module, app):
    async def go():
        async with main_module.startup_status_lifespan(app):
            pass
    asyncio.run(go())


def test_lifespan_reports_a_startup_abort(tmp_path, monkeypatch):
    import main as main_module

    @asynccontextmanager
    async def failing(_app):
        raise PackagedDatabaseError("intern C:/pfad", "PACKAGED_DB_KEY_STORE_UNREADABLE")
        yield  # pragma: no cover

    monkeypatch.setattr(main_module, "lifespan", failing)
    monkeypatch.setattr(main_module, "settings", _settings(tmp_path))
    with pytest.raises(PackagedDatabaseError):
        _run_lifespan(main_module, main_module.app)
    status = json.loads((tmp_path / "startup-x.json").read_text(encoding="ascii"))
    assert status["reason_code"] == "PACKAGED_DB_KEY_STORE_UNREADABLE"


def test_lifespan_writes_nothing_after_a_successful_start(tmp_path, monkeypatch):
    import main as main_module

    @asynccontextmanager
    async def ok(_app):
        yield

    @asynccontextmanager
    async def fails_on_shutdown(_app):
        yield
        raise RuntimeError("Fehler beim Beenden")

    monkeypatch.setattr(main_module, "settings", _settings(tmp_path))
    monkeypatch.setattr(main_module, "lifespan", ok)
    _run_lifespan(main_module, main_module.app)
    monkeypatch.setattr(main_module, "lifespan", fails_on_shutdown)
    with pytest.raises(RuntimeError):
        _run_lifespan(main_module, main_module.app)
    assert not (tmp_path / "startup-x.json").exists()


def test_app_uses_the_status_lifespan():
    import main as main_module

    source = Path(main_module.__file__).read_text(encoding="utf-8")
    assert "lifespan=startup_status_lifespan," in source


# --- Gleichlauf Backend / Shell -------------------------------------------------
def test_backend_shell_reader_and_shell_texts_know_the_same_reasons():
    reader = (DESKTOP / "startup-status.js").read_text(encoding="utf-8")
    block = reader[reader.index("const STARTUP_REASONS"):reader.index("});", reader.index("const STARTUP_REASONS"))]
    js = {m.group(1): (m.group(2), m.group(3) == "true")
          for m in re.finditer(r"(\w+): \['(\w+)', (true|false)\]", block)}
    assert js == STARTUP_REASONS
    assert f"const STARTUP_STATUS_SCHEMA = '{STARTUP_STATUS_SCHEMA}';" in reader
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    messages = shell[shell.index("const BACKEND_START_MESSAGES"):shell.index("const BACKEND_START_GENERIC")]
    assert set(re.findall(r"^  ([A-Z_]+): \{", messages, re.M)) == set(STARTUP_REASONS)


def test_shell_no_longer_shows_the_raw_exit_code_message():
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    assert "function describeBackendExit(exitCode, status)" in shell
    assert "Backend exited early with code" not in shell
    assert "Der lokale Python-Server wurde unerwartet beendet. Code:" not in shell
    assert "STARTUP_STATUS_FILE: statusChannel ? statusChannel.file : ''" in shell


# --- Ende-zu-Ende: Backend schreibt, echte Shell-Pruefung liest -------------------
_NODE_READER = r"""
const path = require('path');
const ss = require(path.resolve(process.argv[2]));
const channel = ss.createStartupStatusChannel(process.argv[3]);
process.stdout.write(JSON.stringify(channel) + '\n');
process.stdin.once('data', () => {
  const result = ss.readStartupStatus(channel);
  process.stdout.write(JSON.stringify(result) + '\n');
});
"""


@pytest.mark.parametrize("case", ["valid", "wrong_correlation"])
def test_end_to_end_backend_status_reaches_the_shell_text(tmp_path, case):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node nicht verfuegbar")
    script = tmp_path / "reader.js"
    script.write_text(_NODE_READER, encoding="utf-8")
    proc = subprocess.Popen([node, str(script), str(DESKTOP / "startup-status.js"), str(tmp_path / "runtime")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    channel = json.loads(proc.stdout.readline())
    cid = channel["correlationId"] if case == "valid" else "f" * 32
    cfg = Settings(app_env="development", startup_status_file=channel["file"], startup_correlation_id=cid)
    assert write_startup_failure_status(
        cfg, PackagedDatabaseError("x", "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB")) is True
    out, _ = proc.communicate("lesen\n", timeout=30)
    result = json.loads(out.strip().splitlines()[-1])
    assert not Path(channel["file"]).exists(), "nach einmaligem Lesen geloescht"
    if case == "valid":
        assert result["problem"] is None
        assert result["status"]["reason_code"] == "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB"
    else:
        assert result == {"status": None, "problem": "correlation"}


def test_windows_ci_runs_the_reparse_probe_without_skip():
    """H-210 Pflichtfix 5: der Windows-Job fuehrt die Reparse-Probe aus und
    wertet einen Skip als Fehler."""
    root = Path(__file__).resolve().parents[2]
    workflow = (root / ".github" / "workflows" / "packaging_smoke.yml").read_text(encoding="utf-8")
    assert "runs-on: windows-latest" in workflow
    step = workflow[workflow.index("- name: Startstatus Reparse-Probe (H-210, Windows Pflicht)"):]
    step = step[:step.index("\n      - name:", 10)]
    assert "node --test tests/startup-status.test.js" in step
    assert "tests/test_h208_s4b_startup_status.py" in step
    assert 'grep -q "SKIPPED"' in step
    shell_tests = (root / "ares-desktop" / "tests" / "startup-status.test.js").read_text(encoding="utf-8")
    assert "t.skip(" not in shell_tests
