"""H-212 Betriebsauflage zu #955: rein lesender Preflight vor dem Upgrade.

``scripts/preflight_reference_packages.py`` listet VOR dem Upgrade auf
``e5f1a3c7d9b2`` jede Referenzpaket-Zeile, die die Zustandsregel verletzt
(Zeilen-ID, Paket, Version, Status), schreibt nie und korrigiert nichts.

Belegt (Wegwerf-SQLite auf der geteilten Revision ``a7c3e9f1d2b4``):
- konsistenter Bestand -> Exit 0;
- eine zustandsfremde Altzeile -> Exit 2 und genau diese Zeilen-ID im Bericht;
- die Datenbankdatei ist danach byte-gleich (kein Schreiben, auch kein WAL);
- fehlende Tabelle -> Exit 3;
- die Regel ist textgleich mit ``database.REFERENCE_PACKAGE_STATE_CHECK``.
Die PostgreSQL-Variante prueft ``test_postgres_h208_reference_packages_live.py``.
"""
from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
from pathlib import Path

from sqlalchemy import create_engine, text

from tests.test_h210_reference_package_upgrade import PREVIOUS, _cfg, _seed

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _preflight():
    path = BACKEND_ROOT / "scripts" / "preflight_reference_packages.py"
    spec = importlib.util.spec_from_file_location("preflight_reference_packages", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _shared_revision_db(tmp_path) -> Path:
    from alembic import command

    db = tmp_path / "bestand.db"
    url = f"sqlite:///{db.as_posix()}"
    command.upgrade(_cfg(url), PREVIOUS)
    engine = create_engine(url, future=True)
    try:
        _seed(engine)
    finally:
        engine.dispose()
    return db


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_rule_is_identical_to_the_schema_rule():
    from database import REFERENCE_PACKAGE_STATE_CHECK

    assert _preflight().state_check_sql() == REFERENCE_PACKAGE_STATE_CHECK


def test_consistent_inventory_passes(tmp_path, capsys):
    db = _shared_revision_db(tmp_path)
    assert _preflight().main(["--sqlite", str(db)]) == 0
    assert "keine Zeile verletzt" in capsys.readouterr().out


def test_inconsistent_legacy_row_is_listed_by_id_and_nothing_is_written(tmp_path, capsys):
    db = _shared_revision_db(tmp_path)
    with sqlite3.connect(db) as conn:  # auf der geteilten Revision noch moeglich
        conn.execute("UPDATE reference_packages SET status = 'SUBMITTED' WHERE id = 'entwurf-3'")
    before = _digest(db)
    wal = Path(str(db) + "-wal")
    wal_before = wal.exists() and _digest(wal)
    assert _preflight().main(["--sqlite", str(db)]) == 2
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.startswith("entwurf-3\t")]
    assert lines == ["entwurf-3\tentwurf-3\t1\tSUBMITTED"], out
    assert "bestand-1" not in out and "bestand-2" not in out
    assert "1 Zeile(n)" in out and "REFERENZPAKETE_UPGRADE_PREFLIGHT.md" in out
    assert _digest(db) == before  # byte-gleich: nichts geschrieben, nichts korrigiert
    assert (wal.exists() and _digest(wal)) == wal_before
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT status FROM reference_packages WHERE id = 'entwurf-3'").fetchone() == ("SUBMITTED",)


def test_missing_table_is_reported_without_creating_anything(tmp_path, capsys):
    db = tmp_path / "leer.db"
    sqlite3.connect(db).close()
    before = _digest(db)
    assert _preflight().main(["--sqlite", str(db)]) == 3
    assert "fehlt" in capsys.readouterr().out
    assert _digest(db) == before


def test_preflight_never_contains_a_write_statement():
    source = (BACKEND_ROOT / "scripts" / "preflight_reference_packages.py").read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    body = code[code.index("def violation_query"):]
    for keyword in ("UPDATE ", "DELETE ", "INSERT ", "ALTER ", "DROP ", ".commit("):
        assert keyword not in body, keyword
    assert "mode=ro" in body and "SET TRANSACTION READ ONLY" in body
