"""H-222 (PostgreSQL-Knopf-Sweep): Integritaetspruefung und VACUUM/ANALYZE der
Systemseite sind SQLite-Werkzeuge (PRAGMA). Auf PostgreSQL endeten sie mit 500;
jetzt typisiert 409 wie das Datei-Backup. Auf SQLite unveraendert."""
from __future__ import annotations

import types

import pytest
from fastapi import HTTPException

from routers.system import _require_local_sqlite


def _db(dialect: str):
    return types.SimpleNamespace(get_bind=lambda: types.SimpleNamespace(dialect=types.SimpleNamespace(name=dialect)))


def test_postgres_gets_typed_409_instead_of_pragma_500():
    with pytest.raises(HTTPException) as exc:
        _require_local_sqlite(_db("postgresql"), "Die Integritätsprüfung")
    # Codex H-287 (#1074): Antwort ohne Datenbankprodukt; die Diagnose steht im Protokoll.
    assert exc.value.status_code == 409 and "zentrale Datenbank" in exc.value.detail


def test_sqlite_is_unchanged():
    _require_local_sqlite(_db("sqlite"), "Die Integritätsprüfung")


def test_both_endpoints_use_the_guard():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "routers" / "system.py").read_text(encoding="utf-8")
    assert '_require_local_sqlite(db, "Die Integritätsprüfung")' in text
    assert '_require_local_sqlite(db, "Die Datenbank-Optimierung")' in text
