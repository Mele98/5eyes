"""H-223: die vom Migrationswerkzeug benannt uebersprungenen Altbestands-Tabellen
werden von keinem Code und keiner Migration verwendet. Faengt jemand an, eine
davon zu nutzen, muss sie ins Schema (und damit in die Uebernahme)."""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("migrate_sqlite_to_postgres", BACKEND / "scripts" / "migrate_sqlite_to_postgres.py")
migrator = importlib.util.module_from_spec(_spec)
sys.modules["migrate_sqlite_to_postgres"] = migrator
_spec.loader.exec_module(migrator)


def test_legacy_tables_are_not_used_by_any_code_or_migration():
    offenders = []
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith(("tests/", ".venv", "venv")) or rel == "scripts/migrate_sqlite_to_postgres.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for table in migrator.LEGACY_UNUSED_TABLES:
            if re.search(rf"\b{table}\b", text):
                offenders.append(f"{rel}: {table}")
    assert offenders == []


def test_legacy_tables_are_not_orm_tables():
    import importlib as _il
    import pkgutil

    import models
    from database import Base

    for module in pkgutil.iter_modules(models.__path__):
        _il.import_module(f"models.{module.name}")
    assert not (migrator.LEGACY_UNUSED_TABLES & set(Base.metadata.tables))
