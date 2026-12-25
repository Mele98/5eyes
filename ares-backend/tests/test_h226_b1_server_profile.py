"""H-226 B1 (ADR-016 E2): Serverprofil und Prozessarten, ohne PostgreSQL.

* Konfiguration: Serverprofil verlangt PostgreSQL, eine Prozessrolle, eine
  ausdrueckliche Topologie, Pool- und Timeout-Betriebswerte; jeder fehlende
  Wert sperrt mit dem Code aus ``config/bank_operating_values.json``.
* Startplan: Web migriert nicht, seedet nicht, startet keine Scheduler;
  Worker und Migrator bedienen kein HTTP.
* Lifespan: der echte App-Start folgt dem Plan (Desktop unveraendert).
Die PostgreSQL-Seite (Rollen, kein DDL, Worker-Sperre, Timeouts) belegt
``test_postgres_h226_b1_server_roles_live.py``.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import main
from config import Settings, parse_schema_compatible_revisions, settings
from services import server_profile
from services.server_profile import (
    DESKTOP_PLAN,
    SERVER_PROCESS_ROLE_MISMATCH,
    SERVER_PROCESS_ROLE_NOT_HTTP,
    WEB_PLAN,
    ServerProfileError,
    http_startup_plan,
    require_process_role,
)

PG_URL = "postgresql+psycopg://ares_app@127.0.0.1:5432/ares"
COMPLETE = {
    "server_profile": True,
    "process_role": "web",
    "database_url": PG_URL,
    "deployment_mode": "multi_tenant",
    "tenancy_mode": "multi",
    "db_pool_size": 5,
    "db_max_overflow": 0,
    "db_connect_timeout_seconds": 5,
    "db_statement_timeout_ms": 1500,
    "db_lock_timeout_ms": 500,
    "db_idle_in_transaction_timeout_ms": 2000,
    # H-226 B5d (AC-65): Vertrauensrolle der RLS-Sitzungsvariablen.
    "db_rls_trust_role": "ares_runtime",
    # H-226 B8 (AC-68): Loeschjournal ausserhalb der Datenbank.
    "erasure_journal_dir": "/var/lib/ares/erasure-journal",
    # C-H272-02: signiertes Journal, Kopf getrennt (Testschluessel).
    "erasure_journal_key": "a2FuYXJpZW4tam91cm5hbC1zY2hsdWVzc2VsLTAwMDAwMDAx",
    "erasure_journal_head_dir": "/var/lib/ares/erasure-head",
    # H-226 B2: Schluesselprovider ist im Serverprofil Pflicht (Testschluesselbund).
    "kek_provider": "local",
    "kek_local_keyring": '{"t1": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="}',
    "kek_current_version": "t1",
}
REGISTER = Path(__file__).resolve().parents[1] / "config" / "bank_operating_values.json"


def _settings(**overrides) -> Settings:
    values = {**COMPLETE, **overrides}
    values = {k: v for k, v in values.items() if v is not _DROP}
    return Settings(_env_file=None, **values)


_DROP = object()


def _code(exc: ValidationError) -> str:
    message = str(exc)
    for code in ("SERVER_PROFILE_REQUIRED", "SERVER_DATABASE_NOT_POSTGRES", "SERVER_PROCESS_ROLE_REQUIRED",
                 "BANK_TOPOLOGY_UNDECIDED", "DB_POOL_POLICY_MISSING", "DB_TIMEOUT_POLICY_MISSING",
                 "SCHEMA_COMPATIBILITY_INVALID", "RLS_TRUST_ROLE_MISSING", "ERASURE_JOURNAL_MISSING",
                 "ERASURE_JOURNAL_KEY_MISSING", "ERASURE_JOURNAL_HEAD_MISSING"):
        if code in message:
            return code
    raise AssertionError(message)


def test_complete_server_profile_is_accepted():
    cfg = _settings()
    assert cfg.server_profile and cfg.process_role == "web"


def test_desktop_default_is_unchanged():
    cfg = Settings(_env_file=None)
    assert cfg.server_profile is False and cfg.process_role == "all"
    assert http_startup_plan(cfg) == DESKTOP_PLAN


@pytest.mark.parametrize(("overrides", "code"), [
    ({"server_profile": False}, "SERVER_PROFILE_REQUIRED"),
    ({"database_url": "sqlite:///ares.db"}, "SERVER_DATABASE_NOT_POSTGRES"),
    ({"process_role": "all"}, "SERVER_PROCESS_ROLE_REQUIRED"),
    ({"deployment_mode": _DROP}, "BANK_TOPOLOGY_UNDECIDED"),
    ({"db_pool_size": _DROP}, "DB_POOL_POLICY_MISSING"),
    ({"db_max_overflow": _DROP}, "DB_POOL_POLICY_MISSING"),
    ({"db_pool_size": 0}, "DB_POOL_POLICY_MISSING"),
    ({"db_statement_timeout_ms": _DROP}, "DB_TIMEOUT_POLICY_MISSING"),
    ({"db_lock_timeout_ms": _DROP}, "DB_TIMEOUT_POLICY_MISSING"),
    ({"db_idle_in_transaction_timeout_ms": _DROP}, "DB_TIMEOUT_POLICY_MISSING"),
    ({"db_connect_timeout_seconds": _DROP}, "DB_TIMEOUT_POLICY_MISSING"),
    ({"db_statement_timeout_ms": 0}, "DB_TIMEOUT_POLICY_MISSING"),
    ({"schema_compatible_revisions": "a9c4e2f7b1d3, ;drop"}, "SCHEMA_COMPATIBILITY_INVALID"),
    ({"erasure_journal_dir": _DROP}, "ERASURE_JOURNAL_MISSING"),
    ({"erasure_journal_dir": "  "}, "ERASURE_JOURNAL_MISSING"),
    ({"erasure_journal_key": _DROP}, "ERASURE_JOURNAL_KEY_MISSING"),
    ({"erasure_journal_key": "a3Vyeg=="}, "ERASURE_JOURNAL_KEY_MISSING"),
    ({"erasure_journal_key": "kein base64 !"}, "ERASURE_JOURNAL_KEY_MISSING"),
    ({"erasure_journal_head_dir": _DROP}, "ERASURE_JOURNAL_HEAD_MISSING"),
    ({"erasure_journal_head_dir": "/var/lib/ares/erasure-journal"}, "ERASURE_JOURNAL_HEAD_MISSING"),
    ({"db_rls_trust_role": _DROP}, "RLS_TRUST_ROLE_MISSING"),
    ({"db_rls_trust_role": ""}, "RLS_TRUST_ROLE_MISSING"),
    ({"db_rls_trust_role": "Ares-Runtime"}, "RLS_TRUST_ROLE_MISSING"),
    ({"db_rls_trust_role": "x'; DROP ROLE y; --"}, "RLS_TRUST_ROLE_MISSING"),
])
def test_missing_or_invalid_server_values_refuse_start(overrides, code):
    with pytest.raises(ValidationError) as exc:
        _settings(**overrides)
    assert _code(exc.value) == code


def test_refusal_codes_are_registered_operating_values():
    registered = {e["block_reason"] for e in json.loads(REGISTER.read_text(encoding="utf-8"))["values"]}
    for code in ("BANK_TOPOLOGY_UNDECIDED", "DB_POOL_POLICY_MISSING", "DB_TIMEOUT_POLICY_MISSING"):
        assert code in registered


def test_compatible_revisions_parse_and_validate():
    assert parse_schema_compatible_revisions(" a9c4e2f7b1d3 ,, b5e2c9d4a7f1 ") == {"a9c4e2f7b1d3", "b5e2c9d4a7f1"}
    assert parse_schema_compatible_revisions("") == frozenset()
    assert _settings(schema_compatible_revisions="b5e2c9d4a7f1").schema_compatible_revisions


@pytest.mark.parametrize("role", ["worker", "migrator"])
def test_only_web_serves_http(role):
    with pytest.raises(ServerProfileError) as exc:
        http_startup_plan(SimpleNamespace(server_profile=True, process_role=role))
    assert exc.value.reason_code == SERVER_PROCESS_ROLE_NOT_HTTP


def test_web_plan_has_no_ddl_seed_or_scheduler():
    plan = http_startup_plan(SimpleNamespace(server_profile=True, process_role="web"))
    assert plan == WEB_PLAN
    assert not (plan.migrate_schema or plan.seed_reference_data or plan.start_schedulers)


@pytest.mark.parametrize(("cfg", "role"), [
    (SimpleNamespace(server_profile=False, process_role="all"), "worker"),
    (SimpleNamespace(server_profile=True, process_role="web"), "migrator"),
    (SimpleNamespace(server_profile=True, process_role="migrator"), "worker"),
])
def test_worker_and_migrator_entry_require_matching_role(cfg, role):
    with pytest.raises(ServerProfileError) as exc:
        require_process_role(cfg, role)
    assert exc.value.reason_code == SERVER_PROCESS_ROLE_MISMATCH


# ---------------------------------------------------------------------------
# Echter App-Start
# ---------------------------------------------------------------------------

@pytest.fixture()
def recorded_start(monkeypatch):
    calls: list[str] = []
    real_init_db = main.init_db

    def _init_db(*args, **kwargs):
        calls.append("init_db")
        return real_init_db(*args, **kwargs)

    def _verify(_engine=None):
        calls.append("verify_server_schema")
        # Die lokale Test-DB ist SQLite; das Schema stellt hier der echte
        # init_db bereit, damit die folgenden Startschritte laufen koennen.
        real_init_db()
        return []

    import services.tax.parameters as tax_parameters

    real_seed = tax_parameters.seed_default_tax_parameter_sets

    def _seed(db):
        calls.append("seed")
        return real_seed(db)

    monkeypatch.setattr(main, "init_db", _init_db)
    monkeypatch.setattr(main, "verify_server_schema", _verify)
    monkeypatch.setattr(tax_parameters, "seed_default_tax_parameter_sets", _seed)
    monkeypatch.setattr(server_profile, "start_price_scheduler", lambda: calls.append("price_scheduler"))
    monkeypatch.setattr(server_profile, "start_backup_scheduler", lambda **_: calls.append("backup_scheduler"))
    return calls


def test_desktop_start_is_unchanged(recorded_start, monkeypatch):
    monkeypatch.setattr(settings, "server_profile", False)
    monkeypatch.setattr(settings, "process_role", "all")
    with TestClient(main.app):
        pass
    assert recorded_start == ["init_db", "seed", "price_scheduler", "backup_scheduler"]


def test_web_start_verifies_only(recorded_start, monkeypatch):
    monkeypatch.setattr(settings, "server_profile", True)
    monkeypatch.setattr(settings, "process_role", "web")
    with TestClient(main.app):
        pass
    assert recorded_start == ["verify_server_schema"]


@pytest.mark.parametrize("role", ["worker", "migrator"])
def test_worker_and_migrator_refuse_http_start(recorded_start, monkeypatch, role):
    monkeypatch.setattr(settings, "server_profile", True)
    monkeypatch.setattr(settings, "process_role", role)
    with pytest.raises(ServerProfileError) as exc:
        with TestClient(main.app):
            pass
    assert exc.value.reason_code == SERVER_PROCESS_ROLE_NOT_HTTP
    assert recorded_start == []


def test_module_has_no_lazy_ddl_entry_besides_migrator():
    """Nur run_migrator ruft init_db; Web/Worker pruefen ausschliesslich."""
    source = Path(server_profile.__file__).read_text(encoding="utf-8")
    assert source.count("init_db(") == 1
    assert "def run_migrator" in source


@pytest.mark.parametrize("script", ["server_migrate.py", "server_worker.py"])
def test_entry_scripts_refuse_without_matching_role(script):
    """Ohne Serverprofil: typisierter Abbruch (Exit 2), keine Datenbankarbeit."""
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if k not in {"SERVER_PROFILE", "PROCESS_ROLE"}}
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" / script)],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 2, proc.stderr[-2000:]
    assert json.loads(proc.stderr.strip().splitlines()[-1]) == {
        "status": "refused", "reason_code": SERVER_PROCESS_ROLE_MISMATCH,
    }
