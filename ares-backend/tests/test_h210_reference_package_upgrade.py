"""H-210 Pflichtfix 4: Bestands-Upgrade der Referenzpaket-Haertung (SQLite).

Eine Datenbank, die bereits auf ``a7c3e9f1d2b4`` (H-206/H-207) steht und
Pakete enthaelt, erhaelt die H-208-Haertung ueber die Folgerevision
``e5f1a3c7d9b2`` -- nie durch nachtraegliches Aendern der geteilten Revision.

Ablauf (Wegwerf-SQLite): bis ``a7c3e9f1d2b4`` aufbauen, Bestandszeilen
anlegen; Gegenprobe: dort laesst sich eine zustandsfremde Entscheidungsangabe
noch direkt per SQL setzen. Upgrade auf den Kopf: dieselbe Mutation scheitert,
Spalte und Trigger sind da, Bestand unveraendert. Downgrade: Haertung weg,
Bestand bleibt. Erneutes Upgrade: wieder wirksam. Die PostgreSQL-Variante
(CHECK, Guard) steht in ``test_postgres_h208_reference_packages_live.py``.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import DatabaseError

from tests.test_tenant_database_boundary import _raw_insert

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = "a7c3e9f1d2b4"
REVISION = "e5f1a3c7d9b2"
NOW = "2026-11-29T09:00:00.000Z"
H208_TRIGGERS = {
    "trg_reference_packages_decision_transition", "trg_reference_packages_four_eyes_person",
    "trg_reference_packages_insert_draft", "trg_reference_packages_state_fields_insert",
    "trg_reference_packages_state_fields_update",
}


def _cfg(url: str):
    from alembic.config import Config as AlembicConfig

    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return cfg


def _migration(name: str):
    path = next((BACKEND_ROOT / "alembic" / "versions").glob(f"{name}_*.py"))
    spec = importlib.util.spec_from_file_location(f"rev_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _state(engine) -> dict:
    with engine.connect() as conn:
        triggers = {r[0] for r in conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'reference_packages'"))}
        rows = conn.execute(text("SELECT id, status FROM reference_packages ORDER BY id")).all()
    columns = {c["name"] for c in inspect(engine).get_columns("optimizer_policies")}
    return {"h208_triggers": triggers & H208_TRIGGERS, "line_column": "policy_line_id" in columns,
            "rows": [tuple(r) for r in rows]}


def _seed(engine) -> None:
    with engine.begin() as conn:
        for uid in ("vorbereiter", "freigeber"):
            _raw_insert(conn, "users", id=uid, username=uid, role="portfolio_management")
        for pid in ("bestand-1", "bestand-2"):
            conn.execute(text(
                "INSERT INTO reference_packages (id, package_id, package_version, format_version, "
                "canonical_payload_json, content_sha256, status, prepared_by, prepared_at, submitted_by, "
                "submitted_at, created_at, updated_at) VALUES (:id, :id, 1, 'ares-reference-package/1', '{}', "
                ":h, 'SUBMITTED', 'vorbereiter', :n, 'vorbereiter', :n, :n, :n)"),
                {"id": pid, "h": pid[-1] * 64, "n": NOW})
        conn.execute(text(
            "INSERT INTO reference_packages (id, package_id, package_version, format_version, "
            "canonical_payload_json, content_sha256, status, prepared_by, prepared_at, created_at, updated_at) "
            "VALUES ('entwurf-3', 'entwurf-3', 1, 'ares-reference-package/1', '{}', :h, 'DRAFT', 'vorbereiter', "
            ":n, :n, :n)"), {"h": "3" * 64, "n": NOW})


_LATE_SUPERSEDE = "UPDATE reference_packages SET superseded_at = :n WHERE id = :id"


def test_successor_revision_is_the_single_head_after_the_shared_revision():
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(_cfg("sqlite://"))
    # H-222: Seed-BIGINT (b5e2c9d4a7f1) folgt direkt auf diese Folgerevision.
    assert script.get_heads() == ["d4b8e2c6a9f3"]  # h357c: Stress-Modellfreigabe hinter int4d: D1-6 NAV-Historie hinter fee6d Lauf-Gebuehrenherkunft hinter w41b Beobachtungsstatus hinter D1-12 Handelskalender je Jahresrendite hinter H-328 Tageskurs-Herkunft hinter H-314 W4-1 Produkt-Beta hinter W4-4 Planungsstandard Lebensdauer hinter H-316 Seitengebuehren hinter R-00d Fehlbetrags-Snapshot hinter H-297 Produktdaten-Pruefstatus hinter H-292 BT-18 Zinsreihen-Quarantaene hinter H-292 BT-11 Renditeschluessel hinter H-292 BT-12 Renditeprovenienz hinter K-26 CMA-Index je Firma hinter K-25c MWST-Status der Firma hinter K-25b exakter Wechselkurs hinter E-Mail je Firma eindeutig (H-287) hinter H-226 B5a Integrationskernel hinter H-226 B3a OIDC hinter H-226 B4b Rate-Limit hinter H-226 B4a Machine Principals hinter H-226 B2 KEK-Umschlag hinter C-H225-03 hinter H-222
    assert script.get_revision("b5e2c9d4a7f1").down_revision == REVISION
    assert script.get_revision(REVISION).down_revision == PREVIOUS
    shared = _migration(PREVIOUS)
    # die geteilte Revision bleibt auf ihrem H-207-Stand
    assert "policy_line_id" not in Path(shared.__file__).read_text(encoding="utf-8")
    assert not any("state_fields" in t or "four_eyes_person" in t for t in shared._SQLITE_TRIGGERS)


def test_existing_database_on_the_shared_revision_is_hardened_by_the_successor(tmp_path):
    from alembic import command

    url = f"sqlite:///{tmp_path / 'bestand.db'}"
    cfg = _cfg(url)
    engine = create_engine(url)
    try:
        command.upgrade(cfg, PREVIOUS)
        _seed(engine)
        before = _state(engine)
        assert before["h208_triggers"] == set() and before["line_column"] is False
        # Gegenprobe: auf dem alten Stand laesst sich die Angabe noch einschleusen.
        with engine.begin() as conn:
            conn.execute(text(_LATE_SUPERSEDE), {"n": NOW, "id": "bestand-1"})

        command.upgrade(cfg, "head")
        after = _state(engine)
        assert after["h208_triggers"] == H208_TRIGGERS
        assert after["line_column"] is True
        assert after["rows"] == before["rows"]  # Bestand unveraendert
        with pytest.raises(DatabaseError, match="Entscheidungsangaben"):
            with engine.begin() as conn:
                conn.execute(text(_LATE_SUPERSEDE), {"n": NOW, "id": "bestand-2"})
        # nur die Zustandsregel faengt das: Status "eingereicht" ohne Einreichungsangaben
        with pytest.raises(DatabaseError, match="passen nicht zum Status"):
            with engine.begin() as conn:
                conn.execute(text("UPDATE reference_packages SET status = 'SUBMITTED' WHERE id = 'entwurf-3'"))
        with pytest.raises(DatabaseError, match="nur als Entwurf|passen nicht zum Status"):
            with engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO reference_packages (id, package_id, package_version, format_version, "
                    "canonical_payload_json, content_sha256, status, prepared_by, prepared_at, created_at, "
                    "updated_at) VALUES ('neu', 'neu', 1, 'x', '{}', :h, 'RELEASED', 'vorbereiter', :n, :n, :n)"),
                    {"h": "b" * 64, "n": NOW})

        command.downgrade(cfg, PREVIOUS)
        down = _state(engine)
        assert down["h208_triggers"] == set() and down["line_column"] is False
        assert down["rows"] == before["rows"]

        command.upgrade(cfg, "head")
        assert _state(engine)["h208_triggers"] == H208_TRIGGERS
        with pytest.raises(DatabaseError):
            with engine.begin() as conn:
                conn.execute(text(_LATE_SUPERSEDE), {"n": NOW, "id": "bestand-2"})
    finally:
        engine.dispose()


def test_migration_triggers_match_the_runtime_triggers_in_order():
    from database import REFERENCE_PACKAGE_SQLITE_TRIGGERS, REFERENCE_PACKAGE_STATE_CHECK

    shared = _migration(PREVIOUS)
    successor = _migration(REVISION)
    assert tuple(shared._SQLITE_TRIGGERS) + tuple(successor._SQLITE_TRIGGERS) == REFERENCE_PACKAGE_SQLITE_TRIGGERS
    assert successor._STATE_FIELDS == REFERENCE_PACKAGE_STATE_CHECK


def test_runtime_bypass_name_is_the_tenant_context_name():
    from services import optimizer_policy_lifecycle as lifecycle
    from services.tenant_context import BYPASS_GUC

    assert lifecycle._RLS_BYPASS_GUC == BYPASS_GUC
    guard = _migration(REVISION)._GUARD_H208
    assert f"set_config('{BYPASS_GUC}', 'on', true)" in guard
    assert f"set_config('{BYPASS_GUC}', coalesce(previous_bypass, ''), true)" in guard
