"""Test-session isolation from the live database (Incident 2026-10-15).

Many tests start the FastAPI app via ``TestClient(app)``; its lifespan calls
``init_db()`` on ``settings.db_path``, whose default is the LIVE desktop
database ``~/ares/ares.db``. Parallel test runs therefore executed startup
migrations against real client data and left an interrupted table rebuild
(ANSWERS-MIGRATION-IDEMPOTENT-001).

This conftest is imported by pytest before any test module, i.e. before
``config`` builds its settings: every session gets its own throwaway DB path.
If the live path is reached anyway, the session aborts instead of touching it.

The live path is NOT a literal here: it comes from
``core.db_location.default_db_path()`` -- the same function that supplies the
``config`` default -- and is compared via ``core.db_location.is_live_db_path``
(resolve + normcase + samefile, i.e. symlinks, junctions, hardlinks and
Windows case variants are caught as well). A later rename of the data path
therefore cannot silently disarm this guard.

Parallel runs (pytest-xdist): the controller imports this conftest first and
its ``DB_PATH`` is inherited by every worker process. Without the worker
branch below all workers would share ONE SQLite file and run ``init_db()``
on it concurrently (lock conflicts, migration races). Each worker
(``PYTEST_XDIST_WORKER`` = ``gw0``, ``gw1`` ...) therefore gets its own fresh
temporary directory and DB file. A caller-provided (non-live) ``DB_PATH`` only
decides where those directories are created. A serial run never takes the
worker branch and behaves exactly as before.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from core.db_location import default_db_path, is_live_db_path, sqlite_url_file  # noqa: E402

_XDIST_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")

# H-226 B3c: Node-Testharnesse erhalten xCall() (erzeugtes HTML ruft es; in der
# App liefert es ares-actions.js).
_NODE_STUB = Path(__file__).resolve().parent / "ares_actions_node_stub.js"
if f"--require={_NODE_STUB}" not in os.environ.get("NODE_OPTIONS", ""):
    os.environ["NODE_OPTIONS"] = (os.environ.get("NODE_OPTIONS", "") + f" --require={_NODE_STUB}").strip()


def _worker_db_path(worker: str, inherited: str | None) -> str:
    """Fresh, worker-private throwaway DB path (never the live DB)."""
    base_dir = None
    if inherited and not is_live_db_path(inherited):
        parent = Path(inherited).expanduser().resolve().parent
        if parent.is_dir():
            base_dir = str(parent)
    worker_dir = tempfile.mkdtemp(prefix=f"tests-{worker}-", dir=base_dir)
    return str(Path(worker_dir) / "test.db")


if _XDIST_WORKER:
    os.environ["DB_PATH"] = _worker_db_path(_XDIST_WORKER, os.environ.get("DB_PATH"))
elif not os.environ.get("DB_PATH") or is_live_db_path(os.environ["DB_PATH"]):
    _session_dir = tempfile.mkdtemp(prefix="ares-tests-")
    os.environ["DB_PATH"] = str(Path(_session_dir) / "ares_test.db")

# A2b B-1: Auch Backup- und Log-Verzeichnis liegen neben der Test-DB, nie im
# Datenordner des Benutzerprofils. Der ``config``-Default fuer ``backup_dir``
# zeigt auf das Profil, und ``services.maintenance.ensure_backup_dir()`` legt
# ihn an (etwa ueber den Maintenance-Status) -- eine Test-Session hinterliess
# so ein leeres Backup-Verzeichnis im echten Profil. Immer gesetzt (wie
# TENANT_MASTER_KEK_FILE unten), damit auch eine .env-Angabe nicht greift;
# Tests mit eigenem Verzeichnis setzen ``settings.backup_dir`` auf tmp_path.
_test_data_dir = Path(os.environ["DB_PATH"]).parent
os.environ["BACKUP_DIR"] = str(_test_data_dir / "backups")
os.environ["LOG_DIR"] = str(_test_data_dir / "logs")

# RB-1: Keine Test-Session legt eine echte KEK-Ablage an (etwa im userData-
# Ordner der Desktop-Shell). Leer gesetzt statt entfernt, damit auch eine
# .env-Angabe nicht greift; Tests der Ablage arbeiten nur auf tmp_path.
os.environ["TENANT_MASTER_KEK_FILE"] = ""
# EXE-P (H-187): ebenso keine Ablage des Datenbankschluessels. (Ein TEST-
# Referenzpaket gibt es im Server seit N-935-01 nicht mehr.)
os.environ["DB_KEY_FILE"] = ""
# H-294: die Bestandstests pruefen historische Simulation/Stress im freigegebenen
# Zustand ("Gate offen = bisheriger Stand"). Der Produktionsstandard (gesperrt)
# und jeder Kundenkanal mit geschlossenem Gate: tests/test_h294_backtest_customer_release.py.
os.environ["BACKTEST_CUSTOMER_RELEASE"] = "true"
# w41b3 (A1190-10): kein Nachlauf-Job (Netzabruf) unter TestClient oder in Tests;
# die Nachlauf-Tests rufen ihn ausdruecklich auf.
os.environ["MARKET_DATA_EVENT_FOLLOWUP_ENABLED"] = "false"


# W4-c: Die Master-KEK ist Pflicht (kein Rueckfall auf SECRET_KEY). Jede
# Test-Session bekommt eine eigene, zufaellige Test-KEK, bevor ``config`` seine
# Settings baut; eine explizit gesetzte KEK bleibt unberuehrt. xdist-Worker
# erben sie vom Controller.
if not os.environ.get("TENANT_MASTER_KEK", "").strip():
    from cryptography.fernet import Fernet

    os.environ["TENANT_MASTER_KEK"] = Fernet.generate_key().decode("ascii")


# H11 Nachtrag 1: Schnappschuss des Owner-Profils (~/ares, Alt-Profilordner) vor jedem
# Test (nur Controller bzw. serieller Lauf), Vergleich am Session-Ende.
import _owner_profile_guard  # noqa: E402

_OWNER_HOME = Path.home()  # am Session-Ende gegen dasselbe Home neu ermitteln
_OWNER_PROFILE_ROOTS = _owner_profile_guard.owner_profile_roots(_OWNER_HOME)
_OWNER_PROFILE_BEFORE = None if _XDIST_WORKER else _owner_profile_guard.snapshot(_OWNER_PROFILE_ROOTS)


def live_db_violation(db_path, database_url=None):
    """Name of the setting that points at the live DB, else ``None``."""
    if is_live_db_path(db_path):
        return "DB_PATH"
    url_file = sqlite_url_file(database_url)
    if url_file is not None and is_live_db_path(url_file):
        return "DATABASE_URL"
    return None


def _register_all_orm_models() -> None:
    """Import every module of the ``models`` package once per test process.

    ``Base.metadata`` only knows the tables of model modules that happen to be
    imported. Test files that call ``Base.metadata.create_all()`` without
    importing e.g. ``models.tenant`` were green only when an earlier file in
    the same process had imported it (``NoReferencedTableError`` on
    ``tenants`` when run alone, under sharding or with ``--dist loadfile``).
    Registering all models up front makes every file independent of the
    collection order. Test-only; the application import path is unchanged.
    """
    import importlib
    import pkgutil

    import models

    for module_info in sorted(pkgutil.iter_modules(models.__path__), key=lambda m: m.name):
        importlib.import_module(f"{models.__name__}.{module_info.name}")


def pytest_sessionstart(session):  # noqa: D103
    from config import settings

    violation = live_db_violation(settings.db_path, getattr(settings, "database_url", None))
    if violation:
        import pytest

        pytest.exit(
            f"Test-Session wuerde die LIVE-Datenbank {default_db_path()} verwenden "
            f"({violation}) -- abgebrochen.",
            returncode=3,
        )

    _register_all_orm_models()


# --- Hintergrund-Ressourcen-Guard (Teardown-Hang-Befund 2026-10-20) --------
# Siehe tests/_session_leak_guard.py. Meldet nach dem Lauf noch laufende
# nicht-daemonische Threads und Produkt-Scheduler; ARES_STRICT_LEAK_GUARD=1
# macht daraus einen roten Lauf (Blocking-CI setzt es). Ein Exit-Watchdog
# dumpt einmal alle Thread-Stacks und beendet den Prozess non-zero, falls er
# pytest um ARES_PYTEST_EXIT_WATCHDOG_S (Default 60 s) ueberlebt.
# Phasen davor (Testkoerper, Fixture-Teardown, Session-Ende) begrenzt der
# externe Supervisor scripts/pytest_supervisor.py; die Prozess-Seite dazu
# (Phasen-Events, Stackdump auf Anforderung, Python-Supportmatrix) liegt in
# tests/_session_supervision.py.
import pytest as _pytest

_LEAK_REPORT_KEY = _pytest.StashKey[object]()
_EXIT_STATUS_KEY = _pytest.StashKey[int]()


_WORKER_LEAK_LINES_KEY = _pytest.StashKey[list]()
# Key in xdist's ``workeroutput`` channel (worker -> controller).
_WORKEROUTPUT_LEAK_KEY = "session_leak_guard_lines"


def pytest_configure(config):  # noqa: D103
    import _session_supervision as supervision

    message = supervision.unsupported_python_message()
    if message:
        _pytest.exit(message, returncode=_pytest.ExitCode.USAGE_ERROR)
    supervision.install_stack_dump_handler()
    if not config.pluginmanager.has_plugin("session-supervision"):
        config.pluginmanager.register(supervision.SupervisionPlugin(), "session-supervision")
    supervision.emit("session_start", python=sys.version.split()[0], argv=list(sys.argv))


@_pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):  # noqa: D103
    import _session_leak_guard as guard
    import _session_supervision as supervision

    report = guard.collect()
    session.config.stash[_LEAK_REPORT_KEY] = report
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        # xdist worker: the controller prints the summary and owns the exit
        # status, so the findings travel back over the workeroutput channel.
        workeroutput[_WORKEROUTPUT_LEAK_KEY] = report.lines()
    worker_lines = session.config.stash.get(_WORKER_LEAK_LINES_KEY, [])
    if _OWNER_PROFILE_BEFORE is not None:
        touched = _owner_profile_guard.changes(
            _OWNER_PROFILE_BEFORE, _owner_profile_guard.snapshot(
                (*_OWNER_PROFILE_ROOTS, *_owner_profile_guard.owner_profile_roots(_OWNER_HOME))))
        if touched:
            sys.stderr.write("\nOWNER-PROFIL VERAENDERT (H11 N1) -- Lauf rot:\n  " + "\n  ".join(touched) + "\n")
            session.exitstatus = _pytest.ExitCode.TESTS_FAILED
    lines = report.lines() + worker_lines
    if lines and guard.strict_enabled() and session.exitstatus == 0:
        session.exitstatus = _pytest.ExitCode.TESTS_FAILED
    session.config.stash[_EXIT_STATUS_KEY] = int(session.exitstatus)
    leak_path = supervision.leak_report_path()
    if leak_path is not None:
        guard.write_leak_report_json(
            leak_path,
            report,
            role=supervision.process_role(),
            exit_status=session.exitstatus,
            worker_lines=worker_lines,
        )
    supervision.emit(
        "session_finish_done",
        exit_status=int(session.exitstatus),
        tests_failed=int(getattr(session, "testsfailed", 0) or 0),
        leak_lines=lines,
        strict=guard.strict_enabled(),
    )


@_pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):  # noqa: D103  (xdist controller only)
    worker_lines = getattr(node, "workeroutput", {}).get(_WORKEROUTPUT_LEAK_KEY) or []
    if not worker_lines:
        return
    worker_id = getattr(node, "gateway", None)
    worker_id = getattr(worker_id, "id", "worker")
    collected = node.config.stash.setdefault(_WORKER_LEAK_LINES_KEY, [])
    collected.extend(f"[{worker_id}] {line}" for line in worker_lines)


def pytest_terminal_summary(terminalreporter, exitstatus, config):  # noqa: D103
    import _session_leak_guard as guard

    report = config.stash.get(_LEAK_REPORT_KEY, None)
    lines = [] if report is None else report.lines()
    lines += config.stash.get(_WORKER_LEAK_LINES_KEY, [])
    if not lines:
        return
    terminalreporter.section("Hintergrund-Ressourcen nach Testende", sep="-", yellow=True)
    for line in lines:
        terminalreporter.line(line)
    hint = (
        f"{guard.STRICT_ENV}=1 aktiv: Lauf als fehlgeschlagen gewertet."
        if guard.strict_enabled()
        else "Diese Threads halten den Prozess am Ende am Leben (Interpreter joint sie)."
    )
    terminalreporter.line(hint)


@_pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):  # noqa: D103
    import _session_leak_guard as guard
    import _session_supervision as supervision

    exit_status = config.stash.get(_EXIT_STATUS_KEY, None)
    supervision.emit("unconfigure_done", exit_status=exit_status)

    def _on_fire(seconds, code):
        supervision.emit("exit_watchdog_fired", after_s=seconds, exit_code=code)

    guard.arm_exit_watchdog(exit_status=exit_status, on_fire=_on_fire)


@_pytest.fixture(autouse=True)
def _pdf_missing_glyph_guard(request):
    """N-877-07/09: JEDER Test laeuft unter dem Glyphen-Guard -- ein Zeichen
    ohne Glyphe im eingebetteten Font (.notdef-Kasten) ist rot. Ohne PDF-Text
    ist der Hook wirkungslos (nur Patch/Restore von TTFont.splitString), es
    gibt deshalb kein Dateinamen-Muster mehr. Opt-out nur per
    ``@pytest.mark.allow_missing_glyphs`` (Positivkontrollen)."""
    import _pdf_glyph_guard as guard

    if request.node.get_closest_marker("allow_missing_glyphs"):
        yield
        return
    with guard.glyph_guard(request.node.nodeid):
        yield


@_pytest.fixture(autouse=True, scope="session")
def _ccx_p5_direct_solver_test_vector():
    """CCX P5 / M-2: Tests, die den Optimierer direkt ohne Engine aufrufen,
    erhalten ausdruecklich den Testvektor (tests/p5_test_vectors.py). Der
    Produktivpfad liest ihn nie; der Fail-closed-Fall ist in
    tests/test_ccx_p5_parameter_set.py mit geloeschtem Vektor belegt."""
    from services.optimizer.constraints import set_test_risky_fraction
    from tests.p5_test_vectors import P5_TEST_RISKY_FRACTION

    previous = set_test_risky_fraction(P5_TEST_RISKY_FRACTION)
    yield
    set_test_risky_fraction(previous)


# EXE-P (H-187): TESTWERT. Die Vorlage-Policy des Laufzeit-Seedings traegt im
# Produkt KEIN Gebuehrenmodell mehr (frueher 75 bps "Automatisch erzeugte
# V1-Standard-Policy" -> erfundener Satz im Kostenausweis). Die Bestandstests
# rechnen mit genau diesem Testgebuehrenmodell (byte-gleich zum frueheren
# Default, damit Golden/Snapshots unveraendert bleiben). Der Produktfall ohne
# Gebuehrenvereinbarung ist mit ``@pytest.mark.no_test_fee_model`` belegt
# (tests/test_h187_exe_production_mode.py).
TEST_ONLY_SEED_FEE_MODEL_JSON = '{"default_advisory_fee_bps": 75}'


@_pytest.fixture(autouse=True)
def _h187_test_only_seed_fee_model(request):
    import services.portfolio_engine_house_matrix as _hm

    previous = _hm.RUNTIME_SEED_FEE_MODEL_JSON
    _hm.RUNTIME_SEED_FEE_MODEL_JSON = (
        None if request.node.get_closest_marker("no_test_fee_model") else TEST_ONLY_SEED_FEE_MODEL_JSON
    )
    yield
    _hm.RUNTIME_SEED_FEE_MODEL_JSON = previous


@_pytest.fixture(autouse=True)
def _ccx_p5_no_test_vector_marker(request):
    """N-925-06: ``@pytest.mark.p5_no_test_vector`` loescht den Testvektor fuer
    genau diesen Test -- dort muss jeder Pfad ohne uebergebenen Vektor mit
    ``CCX_PARAMETER_SET_MISSING`` scheitern."""
    if request.node.get_closest_marker("p5_no_test_vector") is None:
        yield
        return
    from services.optimizer.constraints import set_test_risky_fraction

    previous = set_test_risky_fraction(None)
    yield
    set_test_risky_fraction(previous)


@_pytest.fixture(autouse=True, scope="module")
def _c_comp_02_synthetic_product_evidence(request):
    """C-COMP-02: nur die abschliessend gelisteten Bestandsmodule erhalten
    synthetische Produktevidenz ueber den echten Entwurfs-/Freigabeweg
    (tests/product_evidence_test_support.py); alle Gates bleiben aktiv. Jedes
    andere Modul laeuft ohne Evidenz."""
    import product_evidence_test_support as support

    if os.path.basename(str(request.path)) not in support.SYNTHETIC_EVIDENCE_MODULES:
        yield
        return
    with support.synthetic_evidence_for_existing_flows():
        yield


# Codex H-333 C-H333-02: synthetische Tageskursreihen der Tests heissen
# ``backfill:SYN`` bzw. ``backfill:ALT``. Ihre Tage folgen dem Montag-bis-
# Freitag-Raster, dessen Jahresenden mit dem NYSE-Kalender uebereinstimmen.
# Nur fuer Tests als NYSE-kotiert hinterlegt (das Produkt kennt nur die
# Standard-Proxies); Proben ohne Kalender nutzen ein anderes Symbol.
TEST_ONLY_TRADING_VENUES = {"SYN": "XNYS", "ALT": "XNYS"}


@_pytest.fixture(autouse=True)
def _cdx02_test_only_trading_venues():
    from services.market_data import return_provenance as _rp

    added = {k: v for k, v in TEST_ONLY_TRADING_VENUES.items() if k not in _rp.PROXY_TRADING_VENUES}
    _rp.PROXY_TRADING_VENUES.update(added)
    yield
    for key in added:
        _rp.PROXY_TRADING_VENUES.pop(key, None)
