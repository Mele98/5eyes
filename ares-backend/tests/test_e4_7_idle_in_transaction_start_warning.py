"""E4-7 (Audit H-284, Lastprobe E-4): Betriebsdoku und Startwarnung.

Generate haelt seine Transaktion waehrend der ganzen Rechenzeit offen (gemessen
bis 62 s "idle in transaction"). Mit ``idle_in_transaction_session_timeout``
von 20 s scheiterten 7 von 8 parallelen Generates mit 500.

* Der Web-Start schreibt eine Warnzeile, wenn der wirksame Wert groesser 0 und
  kleiner 120 s ist (nie ein Abbruch: Betriebswert des Instituts).
* ``db_pool_timeout_seconds`` macht die Wartezeit auf eine Poolverbindung
  einstellbar (Standard unveraendert 30 s; empfohlen 10 s).
* ``docs/bank/README.md`` nennt die Dimensionierung.

Teil 1 ohne Datenbank (nachgestellte Engine), Teil 2 gegen echtes PostgreSQL
(``POSTGRES_TEST_DATABASE_URL``, sonst uebersprungen).
"""
from __future__ import annotations

import inspect
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import database  # noqa: E402
import main  # noqa: E402
from config import Settings, settings  # noqa: E402

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")
BANK_README = BACKEND_ROOT.parent / "docs" / "bank" / "README.md"


class _FakeConnection:
    def __init__(self, engine):
        self._engine = engine

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement):
        self._engine.statements.append(str(statement))
        if isinstance(self._engine.setting, Exception):
            raise self._engine.setting
        return SimpleNamespace(scalar=lambda: self._engine.setting)


class _FakeEngine:
    """Engine-Attrappe: PostgreSQL-Dialekt, ``pg_settings`` liefert ``setting``."""

    def __init__(self, setting, dialect="postgresql"):
        self.setting = setting
        self.dialect = SimpleNamespace(name=dialect)
        self.statements: list[str] = []
        self.connects = 0

    def connect(self):
        self.connects += 1
        return _FakeConnection(self)


# --------------------------------------------------------------------------
# Teil 1: Startwarnung ohne Datenbank
# --------------------------------------------------------------------------


@pytest.mark.parametrize("setting", ["1", "20000", "60000", "119999"])
def test_value_between_zero_and_120_seconds_warns(setting):
    engine = _FakeEngine(setting)
    message = database.idle_in_transaction_timeout_warning(engine)
    assert message is not None
    assert f"idle_in_transaction_session_timeout ist {setting} ms" in message
    assert "120 s" in message and "docs/bank/README.md" in message
    assert "pg_settings" in engine.statements[0]


@pytest.mark.parametrize("setting", ["0", "120000", "300000", None])
def test_disabled_or_at_least_120_seconds_is_silent(setting):
    assert database.idle_in_transaction_timeout_warning(_FakeEngine(setting)) is None


def test_sqlite_is_not_asked():
    engine = _FakeEngine("20000", dialect="sqlite")
    assert database.idle_in_transaction_timeout_warning(engine) is None
    assert engine.connects == 0


def test_start_check_logs_exactly_one_warning(caplog):
    with caplog.at_level(logging.INFO, logger="database"):
        message = database.warn_if_idle_in_transaction_timeout_too_low(_FakeEngine("20000"))
    assert message
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "idle_in_transaction_session_timeout ist 20000 ms" in warnings[0].getMessage()


def test_start_check_is_silent_for_a_safe_value(caplog):
    with caplog.at_level(logging.INFO, logger="database"):
        assert database.warn_if_idle_in_transaction_timeout_too_low(_FakeEngine("120000")) is None
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_start_check_never_stops_the_start(caplog):
    engine = _FakeEngine(RuntimeError("Verbindung abgelehnt: geheim"))
    with caplog.at_level(logging.INFO, logger="database"):
        assert database.warn_if_idle_in_transaction_timeout_too_low(engine) is None
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert "geheim" not in caplog.text  # nur der Fehlertyp, kein Verbindungstext


def test_web_start_runs_the_check():
    source = inspect.getsource(main.lifespan)
    assert "warn_if_idle_in_transaction_timeout_too_low()" in source
    # nach Schema-Init bzw. Schema-Pruefung, vor dem Start der Dienste
    assert source.index("verify_server_schema()") < source.index(
        "warn_if_idle_in_transaction_timeout_too_low()"
    ) < source.index("enforce_deployment_mode_at_startup()")


# --------------------------------------------------------------------------
# Wartezeit auf eine Poolverbindung
# --------------------------------------------------------------------------


def test_pool_timeout_default_is_unchanged_and_configurable(tmp_path, monkeypatch):
    assert Settings.model_fields["db_pool_timeout_seconds"].default == 30
    with pytest.raises(ValueError):
        Settings(db_pool_timeout_seconds=0)
    engine = database.create_app_engine(db_path=tmp_path / "default.db")
    try:
        assert engine.pool.timeout() == 30
    finally:
        engine.dispose()
    monkeypatch.setattr(settings, "db_pool_timeout_seconds", 10)
    engine = database.create_app_engine(db_path=tmp_path / "tuned.db")
    try:
        assert engine.pool.timeout() == 10
    finally:
        engine.dispose()


# --------------------------------------------------------------------------
# Betriebsdoku
# --------------------------------------------------------------------------


def test_bank_readme_documents_the_sizing():
    text = BANK_README.read_text(encoding="utf-8")
    assert "\r" not in text
    start = text.index("### Dimensionierung: Web-Prozesse, Verbindungspool und PostgreSQL (E-4)")
    section = text[start:text.index("### Datenbankrollen (B1b)")]
    for needle in (
        "`DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=10`",
        "`DB_POOL_TIMEOUT_SECONDS=10`",
        "mindestens Web-Prozesse × 20 + 10",
        "`SOLVER_MAX_CONCURRENT`",
        "1–2 je Web-Prozess",
        "mindestens 120 s, oder für die App-Rolle abgeschaltet (0)",
        "`DB_IDLE_IN_TRANSACTION_TIMEOUT_MS=120000`",
        "während der ganzen Rechenzeit",
        "Warnung beim Start",
    ):
        assert needle in section, needle
    # Jede genannte Umgebungsvariable ist eine echte Einstellung.
    for env_name in ("DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_POOL_TIMEOUT_SECONDS",
                     "SOLVER_MAX_CONCURRENT", "DB_IDLE_IN_TRANSACTION_TIMEOUT_MS"):
        assert env_name.lower() in Settings.model_fields, env_name
    assert f"{database.GENERATE_MIN_IDLE_IN_TRANSACTION_MS // 1000} s" in section


# --------------------------------------------------------------------------
# Teil 2: echtes PostgreSQL
# --------------------------------------------------------------------------

_needs_pg = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)


def _pg_engine(timeout_ms: int | None):
    pytest.importorskip("psycopg")
    assert POSTGRES_URL is not None
    connect_args = {}
    if timeout_ms is not None:
        # wirkt wie eine Vorgabe an Rolle oder Datenbank: gilt ab Sitzungsbeginn
        connect_args["options"] = f"-c idle_in_transaction_session_timeout={timeout_ms}"
    return create_engine(POSTGRES_URL, connect_args=connect_args)


@_needs_pg
@pytest.mark.parametrize("timeout_ms, warns", [(20000, True), (119999, True), (120000, False), (0, False)])
def test_postgres_effective_session_value_decides(timeout_ms, warns, caplog):
    engine = _pg_engine(timeout_ms)
    try:
        with caplog.at_level(logging.WARNING, logger="database"):
            message = database.warn_if_idle_in_transaction_timeout_too_low(engine)
    finally:
        engine.dispose()
    assert bool(message) is warns
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == (1 if warns else 0)
    if warns:
        assert f"ist {timeout_ms} ms" in message


@_needs_pg
@pytest.mark.parametrize("timeout_ms, warns", [(60000, True), (120000, False)])
def test_postgres_server_profile_operating_value_is_seen(monkeypatch, timeout_ms, warns):
    """Serverprofil: Ares setzt den Betriebswert je Verbindung; die Pruefung liest genau ihn."""
    monkeypatch.setattr(settings, "db_statement_timeout_ms", 30000)
    monkeypatch.setattr(settings, "db_lock_timeout_ms", 5000)
    monkeypatch.setattr(settings, "db_idle_in_transaction_timeout_ms", timeout_ms)
    engine = _pg_engine(None)
    database.attach_server_session_timeouts(engine)
    try:
        message = database.idle_in_transaction_timeout_warning(engine)
    finally:
        engine.dispose()
    assert bool(message) is warns


def test_container_smoke_follows_the_documented_minimum():
    """Auflage der Abnahme vom 15.12.2026: der Container-Smoke setzte 60000 ms,
    loeste damit bei jedem Lauf die neue Startwarnung aus und widersprach der
    Betriebsdoku. Jede Stelle im Repo, die den Wert fest setzt, haelt die
    Untergrenze ein (0 = abgeschaltet waere im Serverprofil unzulaessig)."""
    import re
    from pathlib import Path as _Path

    import database as db_module

    repo = _Path(__file__).resolve().parents[2]
    smoke = (repo / "ares-backend" / "container" / "ci_smoke.sh").read_text(encoding="utf-8")
    values = [int(v) for v in re.findall(r"DB_IDLE_IN_TRANSACTION_TIMEOUT_MS=(\d+)", smoke)]
    assert values, "ci_smoke.sh setzt DB_IDLE_IN_TRANSACTION_TIMEOUT_MS nicht mehr"
    assert all(v >= db_module.GENERATE_MIN_IDLE_IN_TRANSACTION_MS for v in values), values
    readme = (repo / "docs" / "bank" / "README.md").read_text(encoding="utf-8")
    documented = [int(v) for v in re.findall(r"DB_IDLE_IN_TRANSACTION_TIMEOUT_MS=(\d+)", readme)]
    assert documented and all(v >= db_module.GENERATE_MIN_IDLE_IN_TRANSACTION_MS for v in documented), documented


def test_bank_readme_marks_120_seconds_as_temporary_aid_not_a_release():
    """Bank-Gate (Codex H-287, 17.12.2026): 120 s sind eine befristete
    Betriebshilfe, ausdruecklich KEINE Produktionsfreigabe; die Bedingungen
    vor dem ersten Bankkunden stehen dabei."""
    text = BANK_README.read_text(encoding="utf-8")
    start = text.index("### Dimensionierung: Web-Prozesse, Verbindungspool und PostgreSQL (E-4)")
    section = text[start:text.index("### Datenbankrollen (B1b)")]
    flat = " ".join(section.split())
    for needle in (
        "Einordnung der 120 s: befristete Betriebshilfe, keine Produktionsfreigabe",
        "ist eine befristete Betriebshilfe",
        "Er ist keine Produktionsfreigabe",
        "Vor dem ersten Bankkunden muss nachgewiesen sein",
        "beendet danach die Lesetransaktion",
        "typisierten Konflikt",
        "getrennte Budgets",
        "mehrere Web-Prozesse, Dauerlast",
        "keine Zusage für ein Service-Level",
    ):
        assert needle in flat, needle
    # Die Einordnung steht VOR der Startwarnung, nicht in einer Fussnote.
    assert flat.index("Er ist keine Produktionsfreigabe") < flat.index("Warnung beim Start")
